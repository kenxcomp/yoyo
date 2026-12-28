"""Read projections compared with real owner state and Git files."""
from pathlib import Path
import shutil

from fixtures.standing.support import CATEGORY, Sandbox, fields
from kerrigan_support import KerriganFixture, envelope, numbered
from native_bridge_support import BridgeCase, ModelsCase, OwnerBridge, RetryCase, THREAD, inventory, isolated_fixture
from settlement_support import SettlementSupport
from retirement_support import RetirementFixture
from sidebar_support import TASK
import test_autonomous_panel


class Reading(BridgeCase):
    def test_reads_change_no_file_ref_index_or_object(self):
        repo = self.repo()
        self.start_bridge()
        self.pair()
        checkout = self.registered_checkout(repo)
        before = inventory(self.sandbox)
        self.get("hub", "missing")
        self.get("groups", "empty")
        self.get("audit", "empty", checkoutId=checkout)
        self.get("retry", "empty", checkoutId=checkout, threadId="sample-thread")
        self.get("models", checkoutId=checkout)
        self.assertEqual(inventory(self.sandbox), before)

        with isolated_fixture(ModelsCase) as sample:
            _, retry = sample.retry_fixture()
            sample.settings.change({"action": "save", "scope": "thread", "roles": {"HOST": sample.candidates[0]},
                                    "revision": sample.settings.state()["revision"]})
            with isolated_fixture(KerriganFixture) as hub, isolated_fixture(Audit) as audit:
                hub.start()
                hub.publish()
                sid = audit.enable()
                audit.decision(sid)
                sample.bridge_env.update(T3_KERRIGAN_STATE_DIR=str(hub.state),
                                         T3_AUTONOMOUS_STATE_DIR=str(audit.base))
                sample.start_bridge()
                sample.pair()
                own = sample.registered_checkout(sample.checkout)
                audit_checkout = sample.registered_checkout(audit.repo, "sample-audit")
                sample.register(hub.repo, "sample-hub")
                observed = [sample.sandbox, hub.tmp, audit.tmp]
                before = [inventory(path) for path in observed]
                self.assertTrue(sample.get("hub")["data"]["active"])
                self.assertTrue(sample.get("groups")["data"]["groups"])
                self.assertTrue(sample.get("audit", checkoutId=audit_checkout)["data"]["sessions"])
                self.assertTrue(sample.get("retry", checkoutId=own, threadId=THREAD,
                                           sessionId=retry["id"], candidateId="c1")["data"]["files"])
                self.assertIn("HOST", sample.get("models", checkoutId=own, threadId=THREAD)["data"]["layers"]["thread"])
                self.assertEqual([inventory(path) for path in observed], before)

    def test_unused_modules_are_missing_or_empty(self):
        self.start_bridge()
        self.pair()
        hub = self.get("hub", "missing")["data"]
        self.assertEqual(hub["registration"]["status"], "never")
        self.assertEqual(hub["groupDecisions"], [])
        self.assertEqual(self.get("groups", "missing")["data"]["groups"], [])
        checkout = self.registered_checkout(self.repo())
        self.assertEqual(self.get("groups", "empty")["data"]["groups"], [])
        self.assertEqual(self.get("audit", "empty", checkoutId=checkout)["data"]["sessions"], [])
        retry = self.get("retry", "empty", checkoutId=checkout, threadId="sample-thread")["data"]
        for key in ("snapshots", "combos", "sessions"):
            self.assertEqual(retry[key], [])

    def test_one_damaged_component_leaves_the_others(self):
        repo = self.repo()
        self.start_bridge()
        self.pair()
        checkout = self.registered_checkout(repo)
        hub = Path(self.bridge_env["T3_KERRIGAN_STATE_DIR"])
        hub.mkdir(mode=0o700)
        state = hub / "state.json"
        state.write_text("{damaged")
        state.chmod(0o600)
        self.assertEqual(self.get("hub", "damaged")["data"]["groupDecisions"], [])
        self.get("groups", "empty")
        self.get("audit", "empty", checkoutId=checkout)
        self.get("models", checkoutId=checkout)
        self.assertEqual(state.read_text(), "{damaged")

        with isolated_fixture(ModelsCase) as sample, isolated_fixture(Audit) as audit:
            from communication.group_store import groups_dir

            sid = audit.enable()
            session_files = list((audit.project / "sessions").glob("*.json"))
            audit_file, = [path for path in session_files if sid in path.read_text()]
            sample.bridge_env["T3_AUTONOMOUS_STATE_DIR"] = str(audit.base)
            good = sample.repo("readable")
            bad = sample.repo("unreadable")
            for repository, lead in ((good, "sample-good"), (bad, "sample-bad")):
                sample.owner_command(repository, "t3-flow.py", "group", "bootstrap", "--target", "main",
                                     "--lead", lead, "--project", lead, "--no-send", "--no-inherit-prefs")
            group_file, = list(groups_dir(bad).glob("*.json"))
            sample.start_bridge()
            sample.pair()
            active = sample.registered_checkout(sample.checkout)
            audit_checkout = sample.registered_checkout(audit.repo, "sample-audit")
            sample.register(good, "sample-good")
            sample.register(bad, "sample-bad")
            sample.store.path.parent.mkdir(parents=True, exist_ok=True)
            sample.settings.path.parent.mkdir(parents=True, exist_ok=True)
            cases = (
                ("groups", group_file, "partial", {}),
                ("audit", audit_file, "partial", {"checkoutId": audit_checkout}),
                ("retry", sample.store.path, "damaged", {"checkoutId": active, "threadId": THREAD}),
                ("models", sample.settings.path, "damaged", {"checkoutId": active}),
            )
            for module, path, status, query in cases:
                with self.subTest(module=module):
                    original = path.read_bytes() if path.is_file() else None
                    path.write_text("{damaged")
                    path.chmod(0o600)
                    try:
                        projection = sample.get(module, status, **query)
                        self.assertEqual(path.read_text(), "{damaged")
                        if module == "groups":
                            self.assertEqual(len(projection["data"]["groups"]), 1)
                            self.assertTrue(projection["data"]["problems"])
                        else:
                            self.assertEqual(len(sample.get("groups")["data"]["groups"]), 2)
                        sample.get("health")
                    finally:
                        if original is None:
                            path.unlink()
                        else:
                            path.write_bytes(original)


class Retry(RetryCase):
    def test_store_projection_and_files(self):
        snapshot, session = self.retry_fixture()
        target = self.retry_target()
        result = self.get("retry", **target)["data"]
        self.assertEqual([row["snapshotId"] for row in result["snapshots"]], [snapshot["id"]])
        self.assertEqual([row["label"] for row in result["snapshots"]], [snapshot["label"]])
        projected, = result["sessions"]
        self.assertEqual(projected["sessionId"], session["id"])
        self.assertEqual([candidate["candidateId"] for candidate in projected["candidates"]], ["c1", "c2"])
        before = inventory(self.checkout)
        page = self.get("retry", sessionId=session["id"], candidateId="c1", limit=1, **target)
        filenames = page["data"]["files"]
        self.assertIsNotNone(page["nextCursor"])
        page2 = self.get("retry", sessionId=session["id"], candidateId="c1", limit=1,
                         cursor=page["nextCursor"], **target)
        files = {item["path"]: item for item in filenames + page2["data"]["files"]}
        self.assertEqual(set(files), {"sample.txt", "binary.dat"})
        self.assertEqual((files["sample.txt"]["added"], files["sample.txt"]["removed"]), (1, 1))
        self.assertEqual((files["binary.dat"]["added"], files["binary.dat"]["removed"]), (None, None))
        self.assertIsNone(page2["nextCursor"])
        self.assertEqual(inventory(self.checkout), before)

    def test_blind_session_hides_every_identity(self):
        _, session = self.retry_fixture(blind=True)
        target = self.retry_target()
        data = self.get("retry", **target)["data"]
        projected, = data["sessions"]
        self.assertTrue(projected["blind"])
        self.assertFalse(projected["revealed"])
        for candidate in projected["candidates"]:
            with self.subTest(alias=candidate["alias"]):
                for key in ("provider", "model", "effort", "threadId"):
                    self.assertIsNone(candidate[key])
                self.get("retry", sessionId=session["id"], candidateId=candidate["candidateId"], **target)




class Hub(KerriganFixture, OwnerBridge, BridgeCase):
    def setUp(self):
        super().setUp()
        self.configure_bridge(self.tmp / "native-bridge")
        self.bridge_env["T3_KERRIGAN_STATE_DIR"] = str(self.state)

    def test_items_queue_and_interaction(self):
        self.start()
        regular = self.publish(source="sample-question")["label"]
        marked = self.publish(source="chat-only:sample")["label"]
        self.connect_owner()
        data = self.get("hub")["data"]
        self.assertEqual(data["active"]["label"], regular)
        self.assertEqual(data["active"]["interaction"], {"mode": "answer", "reason": None})
        self.assertEqual([row["label"] for row in data["queue"]], [marked])
        self.assertEqual(data["queue"][0]["interaction"], {"mode": "chat", "reason": "marked"})

    def test_requests_and_continuations(self):
        from test_kerrigan_requests import RequestFixture
        self.start()
        offer = self.hub("none", *RequestFixture.request_args(self))
        self.connect_owner()
        requests = self.get("hub")["data"]["requests"]
        request, = requests
        self.assertEqual(request["label"], offer["label"])
        self.assertEqual(request["continuation"], "choose")
        self.assertEqual(request["offers"], ["Start a new coordinator on main"])
        self.assertTrue(request["prompt"])
        self.assertTrue(request["line"])

    def test_handled_today_and_retired_hub(self):
        self.start()
        label = self.publish()["label"]
        proof = self.proof([(1, "human", f"Dismiss {label}")], active=1)
        self.hub("dismissed", "dismiss", *self.hub_args(), "--item", label, *proof)
        self.connect_owner()
        current = self.get("hub")["data"]
        self.assertIn(label, [row["label"] for row in current["today"]])
        self.assertTrue(current["historyComplete"])
        self.hub("retired", "retire", *self.hub_args())
        self.assertEqual(self.get("hub")["data"]["registration"]["status"], "retired")


class Groups(SettlementSupport, RetirementFixture, OwnerBridge, BridgeCase):
    def setUp(self):
        super().setUp()
        self.configure_bridge(self.tmp / "native-bridge")

    def test_tasks_states_and_unknown_facts(self):
        gid = self.unit()
        self.member(gid, state=True, v2=True)
        self.question(gid, "sample-decision")
        self.connect_owner()
        self.register(self.repo)
        row, = self.get("groups", groupId=gid)["data"]["groups"]
        task, = [task for task in row["tasks"] if task["taskId"] == TASK]
        self.assertEqual(task["state"], "needs_user")
        self.assertEqual(task["reason"]["code"], "decision_open")
        self.assertEqual(task["pr"]["state"], "unknown")
        self.assertIsNone(task["pr"]["url"])


    def test_focus_and_hub_link_across_pages(self):
        owner = KerriganFixture()
        self.addCleanup(owner.doCleanups)
        owner.setUp()
        owner.start()
        question = owner.publish(source="sample-decision")["label"]
        first, second = self.unit(extra=("--stream", "sample-first")), self.unit(
            lead="sample-other", dispatcher="sample-second-dispatcher", extra=("--stream", "sample-second"))
        self.member(first, state=True, v2=True)
        self.question(first, "first-decision")
        self.bridge_env["T3_KERRIGAN_STATE_DIR"] = str(owner.state)
        self.connect_owner()
        self.register(self.repo)
        # The hub's own repository is admitted too, with the group of the unrelated publication.
        third, = {row["groupId"] for row in self.get("hub")["data"]["bus"]}
        groups, cursor = [], {}
        for last in (False, False, True):
            page = self.get("groups", limit=1, **cursor)
            self.assertEqual(page["data"]["focus"]["groupId"], first)
            self.assertEqual(page["nextCursor"] is None, last)
            cursor = {"cursor": page["nextCursor"]}
            groups += page["data"]["groups"]
        self.assertCountEqual([row["groupId"] for row in groups], [first, second, third])
        decision, = next(row["decisions"] for row in groups if row["groupId"] == first)
        self.assertIsNone(decision["hubItem"], f"Unrelated publication {question} must not cross-link")
        publication = owner.publish(at=self.repo, source="first-decision", group=first,
                                    body=envelope("decision", decision="first-decision", options=["First", "Second"]))
        hub = self.get("hub")["data"]
        version = numbered(publication["label"]) + ":1"
        self.assertIn(version, [row["version"] for row in [hub["active"], *hub["queue"]] if row])
        linked = self.get("groups", groupId=first)["data"]["groups"][0]["decisions"][0]
        self.assertEqual(linked["hubItem"], version)



class Audit(Sandbox, OwnerBridge, BridgeCase):
    panel_command = test_autonomous_panel.AutonomousPanel.panel_command
    serve = test_autonomous_panel.AutonomousPanel.serve
    request = test_autonomous_panel.AutonomousPanel.request
    api = test_autonomous_panel.AutonomousPanel.api
    category = test_autonomous_panel.AutonomousPanel.category
    confirm = test_autonomous_panel.AutonomousPanel.confirm

    def setUp(self):
        super().setUp()
        self.configure_bridge(self.tmp / "native-bridge")
        self.bridge_env["T3_AUTONOMOUS_STATE_DIR"] = str(self.base)
        self.env["T3CODE_HOME"] = str(self.t3home)

    def audit_context(self):
        self.connect_owner()
        return self.registered_checkout(self.repo)

    def test_session_fields_match_the_panel(self):
        sid = self.enable()
        decision = fields(self.decision(sid))["DECISION_ID"]
        with self.serve("--session", sid) as panel:
            panel_state = self.api(panel)
            panel_row = self.category(panel_state)
        checkout = self.audit_context()
        rows = self.get("audit", checkoutId=checkout)["data"]["sessions"]
        row, = rows
        self.assertEqual(row["sessionId"], sid)
        data = self.get("audit", checkoutId=checkout, session=row["session"])["data"]
        selected = data["selected"]
        actual, = [entry for entry in selected["categories"] if entry["category"] == CATEGORY]
        self.assertEqual([item["id"] for item in actual["decisions"]], [decision])
        for key in ("sessionId", "status", "scoped", "scopeLabel", "targetBranch",
                    "groupId", "enabledAt", "disabledAt"):
            self.assertEqual(row[key], panel_state["session"][key], key)
        for key in ("category", "label", "eligible", "ineligibleReason", "confirmed", "rule"):
            self.assertEqual(actual[key], panel_row[key], key)
        self.assertEqual(actual["decisions"], panel_row["decisions"])
        for key in ("schedule", "pendingDecisions"):
            self.assertEqual(selected[key], panel_state[key], key)
        self.assertEqual(selected["refusedWaivers"], panel_state.get("refusedWaivers", []))
        self.assertEqual(selected["receipts"], "ok")
        for key in ("digest", "items"):
            self.assertEqual(data["rules"][key], panel_state["rules"][key], key)
        for key in ("total", "offset", "items"):
            self.assertEqual(data["usage"][key], panel_state["audits"][key], key)
        self.assertEqual(data["patrols"], panel_state["patrols"])


    def test_two_live_sessions_rotation_and_scopes(self):
        primary = self.enable()
        secondary = self.enable(*self.group())
        self.assertNotEqual(primary, secondary)
        checkout = self.audit_context()
        rows = self.get("audit", checkoutId=checkout)["data"]["sessions"]
        handles = {row["sessionId"]: row["session"] for row in rows}
        self.assertEqual(set(handles), {primary, secondary})
        for session in (primary, secondary):
            with self.subTest(session=session):
                selected = self.get("audit", checkoutId=checkout, session=handles[session])["data"]["selected"]
                self.assertEqual(selected["session"], handles[session])
        self.good(self.auto("disable", "--session", primary))
        self.enable()   # Takes the live slot, so only the archive still has the first session.
        archive = self.get("audit", checkoutId=checkout, session=handles[primary])["data"]
        self.assertTrue(next(row for row in archive["sessions"] if row["sessionId"] == primary)["archived"])
        self.assert_http_error(self.http("GET", "/v1/audit", query={"session": handles[primary]}),
                               404, "unknown_target")

    def test_scoped_sessions_and_a_similar_repository_key(self):
        label = "Sample independent scope"
        repository_sid = self.enable()
        sid = self.enable("--scope", label)
        checkout = self.audit_context()
        data = self.get("audit")["data"]
        item, = data["sessions"]
        self.assertEqual((item["sessionId"], item["scopeLabel"], item["scoped"]), (sid, label, True))
        self.assert_http_error(self.http("GET", "/v1/audit", query={
            "checkoutId": checkout, "session": item["session"],
        }), 404, "unknown_target")
        self.good(self.auto("disable", "--scope", label, "--session", sid))
        self.enable("--scope", label)
        scoped = self.get("audit")["data"]["sessions"]
        archived, = [record for record in scoped if record["sessionId"] == sid]
        self.assertTrue(archived["archived"])
        self.assertEqual(archived["scopeLabel"], label)
        repository_rows = self.get("audit", checkoutId=checkout)["data"]["sessions"]
        repository, = repository_rows
        self.assertEqual(repository["sessionId"], repository_sid)
        self.assertFalse(repository["scoped"])
        self.assert_http_error(self.http("GET", "/v1/audit", query={"session": repository["session"]}),
                               404, "unknown_target")
        # A repository at /scope-sample would get such a key. Its name alone does not make it a scope.
        similar = self.base / "scope-sample-0123456789ab"
        shutil.copytree(self.project, similar)
        for path in similar.rglob("*.json"):
            path.write_text(path.read_text().replace(self.project_key, similar.name))
        self.assertEqual({row["scopeLabel"] for row in self.get("audit")["data"]["sessions"]}, {label})


class Models(ModelsCase):
    def test_layers_effective_values_and_group_scope(self):
        for scope, route in zip(("global", "project", "thread"), (self.candidates * 2)[1:]):
            self.settings.change({"action": "save", "scope": scope, "roles": {"HOST": route},
                                  "revision": self.settings.state()["revision"]})
        target = self.model_target()
        self.post_catalog(target["checkoutId"])
        data = self.get("models", checkoutId=target["checkoutId"], threadId=THREAD)["data"]
        panel_layers = self.settings.layers(self.settings.load())
        for scope in ("global", "project", "thread", "task"):
            with self.subTest(scope=scope):
                expected = panel_layers[scope]
                self.assertEqual(set(data["layers"][scope]), set(expected))
                if "HOST" in expected:
                    self.assertEqual(data["layers"][scope]["HOST"]["model"], expected["HOST"]["model"])
        self.assertEqual(data["effective"]["HOST"]["origin"], "thread")
        self.assertEqual(data["scope"], {"threadId": THREAD, "threadScope": THREAD, "role": "none"})
        self.assertEqual(len(data["effective"]), 15)

    def test_followed_profile_without_a_catalog(self):
        self.install_followed_profile()
        target = self.model_target()
        data = self.get("models", checkoutId=target["checkoutId"], threadId=THREAD)["data"]
        self.assertEqual(data["catalogStatus"], "missing")
        role = data["effective"]["HOST"]
        self.assertTrue(role["managed"])
        self.assertIsNone(role["available"])
        self.assertEqual(role["origin"], "thread")
        self.assertEqual(role["value"]["model"], self.candidates[0]["model"])
