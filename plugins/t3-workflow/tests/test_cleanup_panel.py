from cleanup_targets_support import PROFILES, PreferenceFixture, panel, profile, project_key


def write(profile_name, scope, value, revision):
    return {"action": "cleanup", "profile": profile_name, "scope": scope, "value": value,
            "cleanupRevision": revision}


class CleanupPanel(PreferenceFixture):
    def state(self, http):
        code, answer = http.json()
        self.assertEqual(code, 200, answer)
        self.assertIn("cleanup", answer, list(answer))
        return answer

    def test_authentication_profiles_scoped_reset_and_projection_refresh(self):
        with panel(self.repo) as http:
            self.assertEqual(http.json(authenticated=False)[0], 403)
            self.assertEqual(http.json(write(PROFILES[0], "global", profile(), "0"), authenticated=False)[0], 403)
            view = self.state(http)["cleanup"]
            self.assertEqual(view["projectKey"], project_key(self.repo))
            for name in PROFILES:
                for scope, value in (("global", profile("worktree")), ("project", profile("remoteBranch"))):
                    code, response = http.json(write(name, scope, value, view["revision"]))
                    self.assertEqual(code, 200, response)
                    self.assertEqual(set(response), {"cleanup", "policy"})
                    view = response["cleanup"]
                    self.assertEqual(view["profiles"][name]["effective"], value)
                    self.assertEqual(view["profiles"][name]["source"], scope)
                    reread = self.state(http)
                    self.assertEqual((view, response["policy"]), (reread["cleanup"], reread["policy"]))
                code, response = http.json(write(name, "project", None, view["revision"]))
                self.assertEqual(code, 200, response)
                view = response["cleanup"]
                self.assertEqual(view["profiles"][name]["source"], "global")
                code, response = http.json(write(name, "global", None, view["revision"]))
                self.assertEqual(code, 200, response)
                view = response["cleanup"]
                self.assertEqual(view["profiles"][name]["status"], "not_configured")

    def test_policy_save_followed_by_cleanup_save_and_old_draft_conflict(self):
        """D6: a policy save returns a usable cleanup revision without reloading."""
        with panel(self.repo) as http:
            state = self.state(http)
            old_draft = write(PROFILES[1], "global", profile("localBranch"), state["cleanup"]["revision"])
            code, saved = http.json({"action": "policy", "scope": "global", "tier": "direct",
                                     "policyRevision": state["policy"]["revision"]})
            self.assertEqual(code, 200, saved)
            self.assertIn("cleanup", saved, saved)
            fresh = write(PROFILES[0], "project", profile("worktree"), saved["cleanup"]["revision"])
            code, saved = http.json(fresh)
            self.assertEqual(code, 200, saved)
            self.assertEqual(saved["policy"]["effective"]["tier"], "direct")
            before = self.strategy.read_bytes()
            messages = []
            for locale in ("en", "zh-CN"):
                code, error = http.json(old_draft, language=locale)
                self.assertEqual(code, 409, error)
                messages.append(error["error"])
            self.assertNotEqual(*messages)
            self.assertEqual(self.strategy.read_bytes(), before)

    def test_plain_directory_rejects_project_and_serves_global(self):
        """D6: ordinary settings accept a plain folder, project cleanup settings do not."""
        with panel(self.tmp) as http:
            view = self.state(http)["cleanup"]
            self.assertEqual(view["projectKey"], "")
            code, refused = http.json(write(PROFILES[0], "project", profile(), view["revision"]))
            self.assertEqual(code, 400, refused)
            code, answer = http.json(write(PROFILES[0], "global", profile(), view["revision"]))
            self.assertEqual(code, 200, answer)

    def test_cleanup_asset_is_served(self):
        with panel(self.repo) as http:
            status, content_type, script = http.request("/cleanup.js")
            self.assertEqual(status, 200)
            self.assertIn("javascript", content_type)
            self.assertIn(b"renderCleanupCards", script)
