"""Tests for web research consent, post-refresh notifications and custom benchmark references."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT.parent)]

import research
from settings import Conflict, Settings, SettingsError, catalog

sys.path.append(str(ROOT.parent / "tests"))
from home_isolation import isolate_home

CAPS = {
    "inheritedProviderInstanceId": "codex",
    "providers": [
        {
            "providerInstanceId": "codex",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [
                {
                    "id": "gpt-6.3-astra",
                    "options": [{"id": "reasoningEffort", "values": ["low", "medium", "high"], "default": "medium"}],
                }
            ],
        }
    ],
}


class ResearchPreferencesTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.repo = Path(self.tmp.name) / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        self.patcher = patch.object(Path, "home", return_value=self.home)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.settings = Settings(self.repo, scope="global", models=catalog(CAPS))

    def _change(self, **payload):
        rev = self.settings.state()["revision"]
        return self.settings.change({"revision": rev, **payload})

    def test_defaults_require_first_time_consent_and_notify_on_refresh(self):
        state = self.settings.state()
        self.assertEqual(
            state["research"],
            dict(webConsent="unasked", webConsentAt="", notifyOnRefresh=True, references=[], excludedReferences=[]),
        )
        meta = research.refresh_meta(self.settings.load())
        self.assertTrue(meta["needsConsent"])
        self.assertFalse(meta["silentAllowed"])
        self.assertTrue(meta["notifyOnRefresh"])

    def test_consent_lifecycle_and_notify_toggle(self):
        s1 = self._change(action="research", webConsent="granted")
        self.assertEqual(s1["research"]["webConsent"], "granted")
        self.assertTrue(s1["research"]["webConsentAt"].endswith("Z"))
        meta = research.refresh_meta(self.settings.load())
        self.assertFalse(meta["needsConsent"])
        self.assertTrue(meta["silentAllowed"])

        s2 = self._change(action="research", notifyOnRefresh=False)
        self.assertFalse(s2["research"]["notifyOnRefresh"])
        self.assertEqual(s2["research"]["webConsent"], "granted")

        s3 = self._change(action="research", webConsent="unasked")
        self.assertEqual(s3["research"]["webConsent"], "unasked")
        self.assertEqual(s3["research"]["webConsentAt"], "")

        s4 = self._change(action="research", webConsent="denied")
        self.assertEqual(s4["research"]["webConsent"], "denied")
        meta_denied = research.refresh_meta(self.settings.load())
        self.assertFalse(meta_denied["needsConsent"])
        self.assertFalse(meta_denied["silentAllowed"])

    def test_custom_references_and_exclusions_validation(self):
        # Supports public HTTPS URLs (with auto-label fallback), named benchmarks without URL, and exclusions.
        self._change(action="research", addRef={"url": "https://arena.ai/leaderboard"})
        self._change(action="research", addRef={"label": "AgentDuel", "url": "https://agentduel.com/leaderboard"})
        self._change(action="research", addRef={"label": "Theo's benchmark", "note": "Personal coding eval"})
        state = self._change(action="research", addExcluded="Terminal-Bench")

        refs = state["research"]["references"]
        self.assertEqual(len(refs), 3)
        self.assertEqual(refs[0], {"label": "arena.ai", "url": "https://arena.ai/leaderboard", "note": ""})
        self.assertEqual(refs[1], {"label": "AgentDuel", "url": "https://agentduel.com/leaderboard", "note": ""})
        self.assertEqual(refs[2], {"label": "Theo's benchmark", "url": "", "note": "Personal coding eval"})
        self.assertEqual(state["research"]["excludedReferences"], ["Terminal-Bench"])

        # Case-insensitive dedup on excluded references
        state = self._change(action="research", addExcluded="terminal-bench")
        self.assertEqual(state["research"]["excludedReferences"], ["Terminal-Bench"])

        # Removal by URL and by label
        state = self._change(action="research", removeRef="https://arena.ai/leaderboard")
        self.assertEqual([r["label"] for r in state["research"]["references"]], ["AgentDuel", "Theo's benchmark"])
        state = self._change(action="research", removeRef="theo's benchmark")
        self.assertEqual([r["label"] for r in state["research"]["references"]], ["AgentDuel"])
        state = self._change(action="research", removeExcluded="TERMINAL-BENCH")
        self.assertEqual(state["research"]["excludedReferences"], [])

    def test_rejects_unsafe_urls_and_stale_revisions(self):
        for bad_url in (
            "http://arena.ai/leaderboard",
            "https://localhost/bench",
            "https://internal.local/bench",
            "https://vendor.invalid/bench",
            "https://arena.ai/leaderboard?token=secret",
            "https://user@arena.ai/leaderboard",
            "javascript:alert(1)",
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(SettingsError):
                    self._change(action="research", addRef={"label": "Bad", "url": bad_url})

        with self.assertRaises(SettingsError):
            self._change(action="research", addRef={"label": "", "url": ""})

        stale_rev = self.settings.state()["revision"]
        self._change(action="research", webConsent="granted")
        with self.assertRaises(Conflict):
            self.settings.change({"revision": stale_rev, "action": "research", "webConsent": "denied"})

    def test_cli_research_and_refresh_status(self):
        caps_path = Path(self.tmp.name) / "caps.json"
        caps_path.write_text(json.dumps(CAPS), encoding="utf-8")
        env = {**os.environ, "HOME": str(self.home)}
        panel = str(ROOT / "panel.py")

        def run(*args):
            res = subprocess.run([sys.executable, "-B", panel, *args], capture_output=True, text=True, env=env, check=True)
            return json.loads(res.stdout)

        status0 = run("refresh-status", "--capabilities", str(caps_path))
        self.assertEqual(status0["status"], "missing")
        self.assertEqual(status0["research"]["webConsent"], "unasked")
        self.assertTrue(status0["research"]["needsConsent"])
        self.assertFalse(status0["research"]["silentAllowed"])

        granted = run("research", "set-consent", "granted")
        self.assertEqual(granted["webConsent"], "granted")
        self.assertTrue(granted["silentAllowed"])

        run("research", "add-ref", "--label", "Arena", "--url", "https://arena.ai/leaderboard")
        run("research", "add-ref", "--label", "AgentDuel", "--url", "https://agentduel.com/leaderboard")
        run("research", "add-ref", "--label", "Theo's benchmark")
        run("research", "exclude-ref", "Terminal-Bench")

        shown = run("research", "show")
        self.assertEqual(len(shown["references"]), 3)
        self.assertEqual(shown["excludedReferences"], ["Terminal-Bench"])

        status1 = run("refresh-status", "--capabilities", str(caps_path))
        self.assertEqual(status1["research"]["webConsent"], "granted")
        self.assertEqual(len(status1["research"]["references"]), 3)
        self.assertEqual(status1["research"]["excludedReferences"], ["Terminal-Bench"])

    def test_provider_auto_detection_exclude_and_manual_fallback(self):
        multi_caps = {
            "inheritedProviderInstanceId": "codex",
            "providers": [
                {
                    "providerInstanceId": "codex",
                    "displayName": "Codex",
                    "canRunChildTask": True,
                    "canRunCrossProviderChildTask": True,
                    "models": [
                        {"id": "gpt-6.3-astra", "options": [{"id": "reasoningEffort", "values": ["medium", "high"], "default": "medium"}]},
                        {"id": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "values": ["low", "medium"], "default": "low"}]},
                    ],
                },
                {
                    "providerInstanceId": "kimi",
                    "displayName": "Kimi Plan",
                    "access": "unknown",
                    "canRunChildTask": True,
                    "canRunCrossProviderChildTask": True,
                    "models": [
                        {"id": "kimi-k3", "options": [{"id": "effort", "values": ["medium", "high"], "default": "medium"}]},
                    ],
                },
            ],
        }
        s = Settings(self.repo, scope="global", models=catalog(multi_caps))
        st0 = s.state()
        # Codex (enabled in T3 Code, no explicit denial) auto-detected as available; Kimi (explicit unknown) needs manual fallback.
        self.assertEqual(st0["confirmed"], [True, True, False])
        self.assertEqual(st0["excludedProviders"], [])

        # Manually exclude Codex (e.g. pay-as-you-go API key)
        st1 = s.change({"revision": st0["revision"], "action": "confirm", "provider": "codex", "all": True, "subscribed": False})
        self.assertEqual(st1["excludedProviders"], ["codex"])
        self.assertEqual(st1["confirmed"], [False, False, False])

        # Re-enable Codex and manually confirm Kimi Plan fallback
        st2 = s.change({"revision": st1["revision"], "action": "confirm", "provider": "codex", "all": True, "subscribed": True})
        self.assertEqual(st2["excludedProviders"], [])
        self.assertEqual(st2["confirmed"], [True, True, False])

        st3 = s.change({"revision": st2["revision"], "action": "confirm", "provider": "kimi", "all": True, "subscribed": True})
        self.assertEqual(st3["confirmedProviders"], ["kimi"])
        self.assertEqual(st3["confirmed"], [True, True, True])

        # New model later added to Kimi Plan inherits provider confirmation automatically
        multi_caps["providers"][1]["models"].append(
            {"id": "kimi-k3.5", "options": [{"id": "effort", "values": ["medium"], "default": "medium"}]}
        )
        s2 = Settings(self.repo, scope="global", models=catalog(multi_caps))
        self.assertEqual(s2.state()["confirmed"], [True, True, True, True])

    def test_activating_newer_evidence_marks_stale_profile_demoted_without_dropping_guards(self):
        from recommendations import cache

        day = cache.today().isoformat()
        ev1 = {
            "schema": 1,
            "asOf": day,
            "cases": [{
                "kind": "leaderboard",
                "role": "HOST",
                "problem": "routine",
                "criteria": "AgentDuel Elo v1",
                "harness": "AgentDuel",
                "unit": "Elo",
                "minScore": 950,
                "candidates": [{
                    "provider": "codex",
                    "model": "gpt-6.3-astra",
                    "version": "gpt-6.3-astra",
                    "family": "openai-gpt-6",
                    "effortKey": "reasoningEffort",
                    "sources": [
                        {"kind": "official", "url": "https://openai.com/news/", "date": day},
                        {"kind": "price", "url": "https://openai.com/api/pricing/", "date": day},
                        {"kind": "benchmark", "url": "https://agentduel.com/leaderboard", "date": day},
                    ],
                    "ratings": [{"effort": "high", "score": 1219, "costMicros": 1470000, "elapsedSeconds": 228}],
                }],
            }],
        }
        v1 = cache.activate(ev1, self.settings.models, "none")
        st0 = self.settings.state()
        rec = st0["recommendation"]
        st1 = self.settings.change({
            "revision": st0["revision"],
            "action": "profile",
            "scope": "global",
            "mode": "best",
            "follow": False,
            "problem": "routine",
            "version": v1,
            "comparison": rec["comparison"],
        })
        self.assertEqual(st1["profiles"]["global"]["mode"], "best")
        self.assertEqual(st1["demotedScopes"], [])

        ev2 = json.loads(json.dumps(ev1))
        ev2["cases"][0]["criteria"] = "AgentDuel Elo v2"
        ev2["cases"][0]["candidates"][0]["ratings"][0]["score"] = 1230
        cache.activate(ev2, self.settings.models, v1)

        st2 = self.settings.state()
        self.assertIn("global", st2["demotedScopes"])
        self.assertEqual(st2["layers"]["global"]["HOST"]["model"], "gpt-6.3-astra")
        # Excluding provider still blocks dispatch on the stale profile (guards preserved).
        st3 = self.settings.change({
            "revision": st2["revision"],
            "action": "confirm",
            "provider": "codex",
            "all": True,
            "confirmMode": "exclude",
            "subscribed": False,
        })
        self.assertIn("HOST", st3["blocked"]["global"])
        with self.assertRaises(SettingsError):
            self.settings.overrides(wanted={"HOST"})

    def test_unrecognized_access_fails_closed_and_mixed_provider_controls_stay_isolated(self):
        mixed_caps = {
            "inheritedProviderInstanceId": "mixed",
            "providers": [{
                "providerInstanceId": "mixed",
                "displayName": "Mixed Provider",
                "canRunChildTask": True,
                "canRunCrossProviderChildTask": True,
                "models": [
                    {"id": "auto-model", "options": [{"id": "effort", "values": ["high"], "default": "high"}]},
                    {"id": "paid-model", "access": "paid", "options": [{"id": "effort", "values": ["high"], "default": "high"}]},
                ],
            }],
        }
        models = catalog(mixed_caps)
        self.assertEqual(models[("mixed", "auto-model")]["access"], "subscribed")
        self.assertEqual(models[("mixed", "auto-model")]["accessSource"], "t3-provider")
        # Unrecognized access ("paid") MUST fail closed to unknown, never subscribed.
        self.assertEqual(models[("mixed", "paid-model")]["access"], "unknown")
        self.assertEqual(models[("mixed", "paid-model")]["accessSource"], "explicit")

        s = Settings(self.repo, scope="global", models=models)
        st0 = s.state()
        self.assertEqual(st0["confirmed"], [True, False])

        # Exclude auto-detected models without touching explicit unknown model
        st1 = s.change({"revision": st0["revision"], "action": "confirm", "provider": "mixed",
                        "all": True, "confirmMode": "exclude", "subscribed": False})
        self.assertEqual(st1["excludedProviders"], ["mixed"])
        self.assertEqual(st1["confirmed"], [False, False])

        # Re-enabling exclude mode restores auto-model only, never auto-confirms paid-model
        st2 = s.change({"revision": st1["revision"], "action": "confirm", "provider": "mixed",
                        "all": True, "confirmMode": "exclude", "subscribed": True})
        self.assertEqual(st2["excludedProviders"], [])
        self.assertEqual(st2["confirmed"], [True, False])

        # Manual mode explicitly confirms paid-model
        st3 = s.change({"revision": st2["revision"], "action": "confirm", "provider": "mixed",
                        "all": True, "confirmMode": "manual", "subscribed": True})
        self.assertEqual(st3["confirmed"], [True, True])


    def test_unrecognized_access_beats_positive_claim_at_other_level(self):
        def caps(provider_access, model_access):
            provider = {"providerInstanceId": "p", "canRunChildTask": True, "canRunCrossProviderChildTask": True,
                        "models": [{"id": "m", "options": [{"id": "effort", "values": ["high"], "default": "high"}]}]}
            if provider_access is not None:
                provider["access"] = provider_access
            if model_access is not None:
                provider["models"][0]["access"] = model_access
            return {"inheritedProviderInstanceId": "p", "providers": [provider]}
        self.assertEqual(catalog(caps("paid", "subscribed"))[("p", "m")]["access"], "unknown")
        self.assertEqual(catalog(caps("subscribed", "paid"))[("p", "m")]["access"], "unknown")
        self.assertEqual(catalog(caps("paid", "unsubscribed"))[("p", "m")]["access"], "unsubscribed")
        self.assertEqual(catalog(caps("unknown", "subscribed"))[("p", "m")]["access"], "subscribed")

    def test_provider_exclusion_suspends_provider_level_confirmation(self):
        def caps(paid_access):
            model = {"id": "flip", "options": [{"id": "effort", "values": ["high"], "default": "high"}]}
            if paid_access is not None:
                model["access"] = paid_access
            return {"inheritedProviderInstanceId": "mixed", "providers": [{
                "providerInstanceId": "mixed", "canRunChildTask": True, "canRunCrossProviderChildTask": True,
                "models": [model, {"id": "manual", "access": "unknown",
                                   "options": [{"id": "effort", "values": ["high"], "default": "high"}]}]}]}
        s = Settings(self.repo, scope="global", models=catalog(caps(None)))
        st = s.state()
        st = s.change({"revision": st["revision"], "action": "confirm", "provider": "mixed",
                       "all": True, "confirmMode": "manual", "subscribed": True})
        st = s.change({"revision": st["revision"], "action": "confirm", "provider": "mixed",
                       "all": True, "confirmMode": "exclude", "subscribed": False})
        self.assertEqual(st["excludedProviders"], ["mixed"])
        # The excluded model later reports an unrecognized label: the earlier provider-level
        # confirmation must not re-admit it while the exclusion stands.
        s2 = Settings(self.repo, scope="global", models=catalog(caps("paid")))
        self.assertEqual(s2.state()["confirmed"], [False, True])
        st = s2.state()
        st = s2.change({"revision": st["revision"], "action": "confirm", "provider": "mixed",
                        "all": True, "confirmMode": "manual", "subscribed": True})
        self.assertEqual(st["confirmed"], [True, True])

    def test_single_model_revoke_does_not_backfill_suspended_provider_confirmation(self):
        def caps(flip_access):
            flip = {"id": "flip", "options": [{"id": "effort", "values": ["high"], "default": "high"}]}
            if flip_access is not None:
                flip["access"] = flip_access
            return {"inheritedProviderInstanceId": "mixed", "providers": [{
                "providerInstanceId": "mixed", "canRunChildTask": True, "canRunCrossProviderChildTask": True,
                "models": [flip, {"id": "manual", "access": "unknown",
                                  "options": [{"id": "effort", "values": ["high"], "default": "high"}]}]}]}
        s = Settings(self.repo, scope="global", models=catalog(caps(None)))
        st = s.state()
        st = s.change({"revision": st["revision"], "action": "confirm", "provider": "mixed",
                       "all": True, "confirmMode": "manual", "subscribed": True})
        st = s.change({"revision": st["revision"], "action": "confirm", "provider": "mixed",
                       "all": True, "confirmMode": "exclude", "subscribed": False})
        s2 = Settings(self.repo, scope="global", models=catalog(caps("paid")))
        st = s2.state()
        st = s2.change({"revision": st["revision"], "action": "confirm", "provider": "mixed",
                        "model": "manual", "subscribed": False})
        self.assertEqual(st["confirmed"], [False, False])
        self.assertEqual(st["savedConfirmed"], [False, False])

    def test_saved_confirmation_stays_revocable_while_catalogue_denies(self):
        def caps(access):
            return {"inheritedProviderInstanceId": "solo", "providers": [{
                "providerInstanceId": "solo", "canRunChildTask": True, "canRunCrossProviderChildTask": True,
                "models": [{"id": "only", "access": access,
                            "options": [{"id": "effort", "values": ["high"], "default": "high"}]}]}]}
        s = Settings(self.repo, scope="global", models=catalog(caps("unknown")))
        st = s.state()
        s.change({"revision": st["revision"], "action": "confirm", "provider": "solo",
                  "all": True, "confirmMode": "manual", "subscribed": True})
        s2 = Settings(self.repo, scope="global", models=catalog(caps("unsubscribed")))
        st = s2.state()
        self.assertEqual(st["confirmed"], [False])
        self.assertEqual(st["savedConfirmed"], [True])
        st = s2.change({"revision": st["revision"], "action": "confirm", "provider": "solo",
                        "all": True, "confirmMode": "manual", "subscribed": False})
        self.assertEqual(st["savedConfirmed"], [False])
        s3 = Settings(self.repo, scope="global", models=catalog(caps("unknown")))
        self.assertEqual(s3.state()["confirmed"], [False])

    def test_assigned_ui_b_fallback_uses_local_rank(self):
        from profiles import assigned
        def item(model, rank, local, reason=None):
            return {"provider": "p", "model": model, "effortKey": "effort", "effort": "high",
                    "rank": rank, "localRank": local, "reason": reason}
        shared = item("shared", 1, 1)
        ranking = [shared, item("globalSecond", 2, 3), item("blocked", 3, None, "unsubscribed"), item("localSecond", 4, 2)]
        sel = {k: shared[k] for k in ("model", "provider", "effortKey", "effort")}
        entry = {"best": {"selection": sel, "ranking": ranking}, "value": {"selection": None, "ranking": []}}
        picks = assigned({"status": "ok", "roles": {"UI_A": entry, "UI_B": entry}}, "best")
        self.assertEqual(picks["UI_B"]["model"], "localSecond")

if __name__ == "__main__":
    unittest.main()
