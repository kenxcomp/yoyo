"""Revisions, operation IDs, and parity with standalone owner writes."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import signal
from uuid import uuid4

from fixtures.standing.support import CATEGORY
from native_bridge_support import LockCase, ModelsCase, RetryCase, THREAD, isolated_fixture
import test_native_bridge_snapshots


class Equality(ModelsCase):
    def test_audit_writes_match_the_panel(self):
        owner = test_native_bridge_snapshots.Audit()
        self.addCleanup(owner.doCleanups)
        owner.setUp()
        first = owner.enable()
        second = owner.enable(*owner.group())
        owner.decision(first)
        owner.decision(second)
        with owner.serve("--session", first) as panel:
            confirmed = owner.api(panel, owner.confirm(owner.api(panel)))["state"]
        self.assertEqual(confirmed["progress"]["confirmed"], 1)
        checkout = owner.audit_context()
        listed = owner.get("audit", checkoutId=checkout)["data"]["sessions"]
        handle = next(row["session"] for row in listed if row["sessionId"] == second)
        audit = owner.get("audit", checkoutId=checkout, session=handle)["data"]["selected"]
        category, = [row for row in audit["categories"] if row["category"] == CATEGORY]
        decisions = [{field: row[field] for field in ("id", "digest")} for row in category["decisions"]]
        code, _, body = owner.write_action("audit", "confirm", {
            "checkoutId": checkout, "session": handle, "threadId": THREAD, "threadScope": THREAD,
        }, category["revision"], {"category": CATEGORY, "decisions": decisions})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["data"]["operation"]["state"], "completed")
        with owner.serve("--session", second) as panel:
            self.assertEqual(owner.api(panel)["progress"], confirmed["progress"])

        panel_actions = (
            ("rule.create", {"category": CATEGORY, "scope": "project"}),
            ("rule.move", {"category": CATEGORY, "from": "project", "to": "global"}),
            ("rule.revoke", {"category": CATEGORY, "scope": "global"}),
        )
        expected = []
        with owner.serve("--session", first) as panel:
            for action, params in panel_actions:
                state = owner.api(panel)
                state = owner.api(panel, {"action": action, "digest": state["rules"]["digest"], **params})["state"]
                rule = owner.category(state)["rule"]
                expected.append(None if rule is None else (rule["scope"], rule["revision"]))
        for (action, params), want in zip(panel_actions, expected):
            with self.subTest(action=action):
                target = {"checkoutId": checkout, "threadId": THREAD, "threadScope": THREAD}
                if action == "rule.create":
                    target["session"] = handle
                    params = {**params, "decisions": decisions}
                rules = owner.get("audit", checkoutId=checkout)["data"]["rules"]
                code, _, body = owner.write_action("audit", action, target, rules["digest"], params)
                self.assertEqual(code, 200, body)
                self.assertEqual(body["data"]["operation"]["state"], "completed")
                with owner.serve("--session", second) as panel:
                    actual = owner.category(owner.api(panel))["rule"]
                self.assertEqual(None if actual is None else (actual["scope"], actual["revision"]), want)

    def test_retry_writes_match_the_panel(self):
        from retry.panel import RetryPanelApp

        panel = RetryPanelApp(self.store, self.settings.models)
        routes = self.candidates
        panel.handle_action({"action": "saveCombo", "name": "Sample", "routes": routes})
        expected = self.store.load()["savedCombos"]
        panel.handle_action({"action": "deleteCombo", "name": "Sample"})
        target = self.retry_target()
        self.post_catalog(target["checkoutId"])
        revision = self.get("retry", "empty", **target)["revision"]
        result = self.write_action("retry", "combo.save", target, revision,
                                   {"name": "Sample", "routes": routes})
        self.assertEqual(result[0], 200, result[2])
        def named(rows):
            return [{key: value for key, value in row.items() if key != "updatedAt"} for row in rows]

        self.assertEqual(named(self.store.load()["savedCombos"]), named(expected))
        revision = self.get("retry", **target)["revision"]
        self.assertEqual(self.write_action("retry", "combo.delete", target, revision, {"name": "Sample"})[0], 200)
        self.assertEqual(self.store.load()["savedCombos"], [])

        anchor = {"type": "checkpoint", "checkpointId": "sample-checkpoint"}
        snapshot_fields = {"label": "Sample checkpoint", "note": "Sample note", "prompt": "Sample prompt"}
        panel_snapshot = panel.handle_action({"action": "snapshot", "sourcePoint": anchor,
                                              **snapshot_fields})["created"]

        def bridge_write(action, params):
            state = self.get("retry", **target)
            code, _, body = self.write_action("retry", action, target, state["revision"], params)
            self.assertEqual(code, 200, body)
            operation = body["data"]["operation"]
            self.assertEqual(operation["state"], "completed")
            return operation["result"]

        bridge_id = bridge_write("snapshot.create", {"anchor": anchor, **snapshot_fields})["snapshotId"]
        snapshot = next(row for row in self.store.load()["snapshots"] if row["id"] == bridge_id)
        for key in ("label", "note", "prompt", "sourcePoint", "dirtyCount", "headSha"):
            self.assertEqual(snapshot[key], panel_snapshot[key], key)
        bridge_write("snapshot.rename", {"snapshotId": bridge_id, "label": "Renamed checkpoint"})
        renamed = next(row for row in self.store.load()["snapshots"] if row["id"] == bridge_id)
        self.assertEqual(renamed, {**snapshot, "label": "Renamed checkpoint"})
        plan = {"candidates": routes, "mode": "worktree", "blind": False, "prompt": "Try alternatives",
                "originPrompt": "Sample prompt", "replacePrompt": False}
        panel_session = panel.handle_action({"action": "planSession", "snapshotId": panel_snapshot["id"],
                                             "problem": "", "reason": "", **plan})["session"]
        bridge_session_id = bridge_write("session.plan", {"snapshotId": bridge_id, **plan})["sessionId"]
        bridge_session = self.session(bridge_session_id)
        for key in ("mode", "role", "status", "blind", "prompt", "problem", "reason"):
            self.assertEqual(bridge_session[key], panel_session[key], key)
        self.assertEqual([row["model"] for row in bridge_session["candidates"]],
                         [row["model"] for row in panel_session["candidates"]])
        before = self.git(self.checkout, "worktree", "list", "--porcelain")
        panel_closed = panel.handle_action({"action": "resolve", "sessionId": panel_session["id"],
                                            "outcome": "cancelled", "cleanup": False,
                                            "recordMetrics": False})["resolved"]["session"]
        bridge_write("session.close", {"sessionId": bridge_session_id, "outcome": "cancelled"})
        self.assertEqual(self.session(bridge_session_id)["outcome"], panel_closed["outcome"])
        self.assertEqual(self.git(self.checkout, "worktree", "list", "--porcelain"), before)
        panel.handle_action({"action": "deleteSnapshot", "snapshotId": panel_snapshot["id"]})
        bridge_write("snapshot.delete", {"snapshotId": bridge_id})
        self.assertEqual(self.store.load()["snapshots"], [])

    def test_model_and_policy_writes_match_the_panel(self):
        from policy.preferences import read_preferences, save_preferences

        roles = {"HOST": self.candidates[0]}
        panel_state = self.settings.change({"action": "save", "scope": "thread", "roles": roles,
                                            "revision": self.settings.state()["revision"]})
        ui_mode = "dual-model"
        policy = read_preferences(self.settings.keys)
        expected_policy = save_preferences(self.settings.keys, revision=policy["revision"],
                                           scope="thread", ui_design=ui_mode, ui_design_prompt="Sample")
        target = self.model_target()
        self.post_catalog(target["checkoutId"])
        query = {"checkoutId": target["checkoutId"], "threadId": THREAD}
        before = self.get("models", **query)
        result = self.write_action("models", "save", target, before["revision"],
                                   {"scope": "thread", "roles": roles})
        self.assertEqual(result[0], 200, result[2])
        actual = self.get("models", **query)["data"]
        self.assertEqual(self.settings.layers(self.settings.load()), panel_state["layers"])
        result = self.write_action("models", "uiDesign.save", target, actual["policy"]["revision"],
                                   {"scope": "thread", "mode": ui_mode, "prompt": "Sample"})
        self.assertEqual(result[0], 200, result[2])
        self.assertEqual(read_preferences(self.settings.keys), expected_policy)

        for action, panel_action in (("preset.save", "preset"), ("preset.delete", "delete")):
            with self.subTest(action=action):
                panel_params = {"name": "Parity sample"}
                if panel_action == "preset":
                    panel_params["roles"] = roles
                panel_state = self.settings.change({"action": panel_action,
                                                    "revision": self.settings.state()["revision"], **panel_params})
                revision = self.get("models", **query)["revision"]
                response = self.write_action("models", action, target, revision, panel_params)
                self.assertEqual(response[0], 200, response[2])
                self.assertEqual(response[2]["data"]["operation"]["state"], "completed")
                self.assertEqual(self.settings.load()["presets"], panel_state["presets"])
        panel_state = self.settings.change({"action": "save", "scope": "thread", "roles": {},
                                            "revision": self.settings.state()["revision"]})
        revision = self.get("models", **query)["revision"]
        reset = self.write_action("models", "save", target, revision, {"scope": "thread", "roles": {}})
        self.assertEqual(reset[0], 200, reset[2])
        self.assertEqual(self.settings.layers(self.settings.load()), panel_state["layers"])

    def test_planned_session_has_no_problem_or_reason(self):
        snapshot = self.store.create_snapshot(label="Initial", prompt="Sample",
                                              source_point={"type": "run", "runId": "sample-run"})
        target = self.retry_target()
        self.post_catalog(target["checkoutId"])
        revision = self.get("retry", **target)["revision"]
        code, _, result = self.write_action("retry", "session.plan", target, revision, {
            "snapshotId": snapshot["id"], "candidates": self.candidates, "mode": "readonly",
            "prompt": "Sample", "originPrompt": "Sample",
        })
        self.assertEqual(code, 200, result)
        outcome = result["data"]["operation"]["result"]
        session = self.session(outcome["sessionId"])
        self.assertEqual((session.get("problem"), session.get("reason")), ("", ""))
        self.assertEqual(outcome["instruction"]["text"],
                         f"Run /t3-retry for existing session {session['id']}. Dispatch its pending candidates only. "
                         "Do not create another session.")


class Repeating(RetryCase):
    def test_same_id_other_payload_and_restart(self):
        snapshot, _ = self.retry_fixture()
        target = self.retry_target()
        revision = self.get("retry", **target)["revision"]
        fields = {"operationId": str(uuid4())}
        params = {"snapshotId": snapshot["id"], "label": "New label"}
        first = self.write_action("retry", "snapshot.rename", target, revision, params, **fields)
        self.assertEqual(first[0], 200, first[2])
        record = first[2]["data"]["operation"]
        self.assertEqual(record["state"], "completed")
        before = self.store.load()
        repeat = self.write_action("retry", "snapshot.rename", target, revision, params, **fields)
        self.assertEqual(repeat[2]["data"]["operation"], record)
        self.assert_http_error(self.write_action("retry", "snapshot.rename", target, revision,
                                                 {**params, "label": "Different"}, **fields),
                               409, "operation_conflict")
        instance = self.discovery["instanceId"]
        self.bridge_command("stop", outcome="stopped")
        self.start_bridge()
        self.pair()
        self.assert_http_error(self.write_action("retry", "snapshot.rename", target, revision,
                                                 params, instanceId=instance, **fields),
                               409, "operation_expired")
        self.assertEqual(self.get(f"operations/{fields['operationId']}")["data"]["operation"], record)
        self.assertEqual(self.store.load(), before)

    def test_lost_reply_and_crash_have_one_effect(self):
        for crash in (False, True):
            with self.subTest(crash=crash), isolated_fixture(RetryCase) as sample:
                snapshot = sample.store.create_snapshot(label="Initial", prompt="Sample",
                    source_point={"type": "run", "runId": "sample-run"})
                marker, release = sample.replace_barrier(sample.store.path, after=crash)
                target = sample.retry_target()
                revision = sample.get("retry", **target)["revision"]
                operation_id = str(uuid4())
                params = {"snapshotId": snapshot["id"], "label": "After reconnect"}
                payload = {"version": 1, "instanceId": sample.discovery["instanceId"], "operationId": operation_id,
                           "expected": revision, "action": "snapshot.rename", "target": target, "params": params}
                conn = http.client.HTTPConnection("127.0.0.1", sample.discovery["port"], timeout=10)
                try:
                    conn.request("POST", "/v1/retry/action", body=json.dumps(payload).encode(),
                                 headers={**sample.headers(), "Content-Type": "application/json"})
                    sample.wait(lambda: marker.exists() and marker.stat().st_size, "The owner write must reach disk")
                    if crash:
                        os.kill(int(marker.read_text()), signal.SIGKILL)
                finally:
                    conn.close()
                    release.touch()
                if crash:
                    sample.start_bridge()
                    sample.pair()
                sample.wait(lambda: sample.store.load()["snapshots"][0]["label"] == params["label"],
                            "An admitted write must complete once after a lost reply")
                operation, = [path for path in sample.runtime_directory.glob(f"operations/*/{operation_id}.json")]
                if not crash:
                    sample.wait(lambda: json.loads(operation.read_text())["state"] == "completed",
                                "The admitted operation must be recorded")
                result = sample.get(f"operations/{operation_id}")["data"]["operation"]
                self.assertEqual(result["state"], "completed")
                before = sample.store.load()
                repeated = sample.http("POST", "/v1/retry/action", payload=payload)
                if crash:
                    sample.assert_http_error(repeated, 409, "operation_expired")
                else:
                    self.assertEqual(repeated[2]["data"]["operation"], result)
                self.assertEqual(sample.store.load(), before)

    def test_crash_leftovers_are_listed_and_kept(self):
        import http.client
        import os
        import signal

        for boundary in ("snapshot ref", "candidate worktree", "deleted record"):
            with self.subTest(boundary=boundary), isolated_fixture(ModelsCase) as sample:
                snapshot = sample.store.create_snapshot(label="Initial", prompt="Sample",
                    source_point={"type": "run", "runId": "sample-run"})
                if boundary == "snapshot ref":
                    marker, release = sample.git_barrier(("update-ref",), after=True)
                    action = "snapshot.create"
                    params = {"anchor": {"type": "run", "runId": "sample-run"}, "label": "Interrupted"}
                elif boundary == "candidate worktree":
                    marker, release = sample.git_barrier(("worktree", "add"), after=True)
                    action = "session.plan"
                    params = {"snapshotId": snapshot["id"], "candidates": sample.candidates, "mode": "worktree"}
                else:
                    marker, release = sample.replace_barrier(sample.store.path, after=True)
                    action = "snapshot.delete"
                    params = {"snapshotId": snapshot["id"]}
                target = sample.retry_target()
                sample.post_catalog(target["checkoutId"])
                status, _, body = sample.http("POST", "/v1/contexts", payload={
                    "version": 1, "instanceId": sample.discovery["instanceId"],
                    "checkoutId": target["checkoutId"], "threadId": THREAD,
                    "runs": [{"runId": "sample-run", "ordinal": 1, "status": "completed"}],
                })
                self.assertEqual(status, 200, body)
                revision = sample.get("retry", **target)["revision"]
                refs_before = set(sample.git(sample.checkout, "for-each-ref", "--format=%(refname)").splitlines())
                operation_id = str(uuid4())
                with ThreadPoolExecutor(max_workers=1) as pool:
                    job = pool.submit(sample.write_action, "retry", action, target, revision, params,
                                      operationId=operation_id)
                    try:
                        sample.wait(lambda: marker.exists() and marker.stat().st_size, f"Reach {boundary}")
                        os.kill(int(marker.read_text()), signal.SIGKILL)
                        with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
                            job.result()
                    finally:
                        release.touch()
                refs = set(sample.git(sample.checkout, "for-each-ref", "--format=%(refname)").splitlines())
                trees = sample.git(sample.checkout, "worktree", "list", "--porcelain")
                sample.start_bridge()
                sample.pair()
                deleted = boundary == "deleted record"
                result = sample.get(f"operations/{operation_id}", "ok" if deleted else "error")
                operation = result["data"]["operation"]
                self.assertEqual(operation["state"], "completed" if deleted else "failed")
                expected_refs = {snapshot["gitRef"]} if deleted else refs - refs_before
                self.assertEqual({row["name"] for row in operation["leftovers"] if row["kind"] == "ref"},
                                 expected_refs)
                if boundary == "candidate worktree":
                    leftover, = [row["name"] for row in operation["leftovers"] if row["kind"] == "worktree"]
                    self.assertIn(f"worktree {leftover}", trees)
                self.assertEqual(set(sample.git(sample.checkout, "for-each-ref", "--format=%(refname)").splitlines()),
                                 refs)
                self.assertEqual(sample.git(sample.checkout, "worktree", "list", "--porcelain"), trees)

    def test_outdated_state_is_refused(self):
        snapshot, _ = self.retry_fixture()
        target = self.retry_target()
        revision = self.get("retry", **target)["revision"]
        self.store.save_combo("Concurrent change", self.candidates)
        before = self.store.load()
        result = self.write_action("retry", "snapshot.rename", target, revision,
                                   {"snapshotId": snapshot["id"], "label": "Stale rename"})
        body = self.assert_http_error(result, 409, "state_changed")
        self.assertIn("current", body["data"])
        self.assertEqual(self.store.load(), before)


class Scopes(ModelsCase):
    def test_partial_save_keeps_the_successful_part(self):
        from policy.preferences import read_preferences, save_preferences

        target = self.model_target()
        self.post_catalog(target["checkoutId"])
        model = self.get("models", checkoutId=target["checkoutId"], threadId=THREAD)
        policy = read_preferences(self.settings.keys)
        save_preferences(self.settings.keys, revision=policy["revision"], scope="thread",
                         ui_design="external-handoff", ui_design_prompt="Concurrent edit")
        before = read_preferences(self.settings.keys)
        code, _, body = self.write_action("models", "save", target, model["revision"], {
            "scope": "thread", "roles": {"HOST": self.candidates[0]},
            "uiDesign": {"mode": "dual-model", "prompt": "Sample", "expected": model["data"]["policy"]["revision"]},
        })
        self.assertEqual(code, 200, body)
        operation = body["data"]["operation"]
        self.assertEqual(operation["state"], "completed")
        pieces = operation["result"]["parts"]
        self.assertEqual(pieces["uiDesign"]["error"]["code"], "state_changed")
        self.assertIsNone(pieces["models"]["error"])
        self.assertEqual(read_preferences(self.settings.keys), before)
        self.assertEqual(self.settings.layers(self.settings.load())["thread"]["HOST"]["model"],
                         self.candidates[0]["model"])


    def test_group_scope_and_dispatcher_refusal(self):
        from settings import Settings

        group = self.owner_command(self.checkout, "t3-flow.py", "group", "bootstrap",
                                   "--target", "main", "--lead", THREAD, "--project", "sample",
                                   "--no-send", "--no-inherit-prefs")
        self.owner_command(self.checkout, "t3-flow.py", "group", "bind-dispatcher",
                           "--group", group["groupId"], "--dispatcher", "sample-dispatcher", "--no-send")
        self.start_bridge()
        self.pair()
        checkout = self.registered_checkout(self.checkout)
        self.post_catalog(checkout)
        catalog = self.get("models", checkoutId=checkout, threadId=THREAD)
        target = {"checkoutId": checkout, "threadId": THREAD, "threadScope": group["groupScopeId"], "taskId": None}
        params = {"scope": "thread", "roles": {"HOST": self.candidates[0]}}
        result = self.write_action("models", "save", target, catalog["revision"], params)
        self.assertEqual(result[0], 200, result[2])
        owner = Settings(self.checkout, group["groupScopeId"])
        self.assertEqual(owner.layers(owner.load())["thread"]["HOST"]["model"], self.candidates[0]["model"])
        self.assertNotIn("HOST", self.settings.layers(self.settings.load())["thread"])
        previous = self.settings.load()
        model = self.get("models", checkoutId=checkout, threadId="sample-dispatcher")
        self.assert_http_error(self.write_action(
            "models", "save", {**target, "threadId": "sample-dispatcher"}, model["revision"], params),
            409, "dispatcher_context")
        self.assertEqual(self.settings.load(), previous)

    def test_group_creation_and_binding_race(self):
        from communication.group_store import groups_dir, groups_root
        from settings import Settings

        for mutation in ("bootstrap", "bind-dispatcher"):
            with self.subTest(mutation=mutation), isolated_fixture(LockCase) as sample:
                model_lock = groups_root(sample.checkout) / "groups.lock"
                waits = sample.observe_lock(model_lock)
                initial = {"HOST": sample.candidates[0]}
                sample.settings.change({"action": "save", "scope": "thread", "roles": initial,
                                        "revision": sample.settings.state()["revision"]})
                if mutation == "bootstrap":
                    thread = THREAD
                    owner_args = ("bootstrap", "--target", "main", "--lead", thread, "--project", "sample")
                    expected = "scope_changed"
                else:
                    group = sample.owner_command(sample.checkout, "t3-flow.py", "group", "bootstrap",
                        "--target", "main", "--lead", THREAD, "--project", "sample", "--no-send")
                    thread = "sample-dispatcher"
                    owner_args = ("bind-dispatcher", "--group", group["groupId"], "--dispatcher", thread)
                    expected = "dispatcher_context"
                sample.start_bridge()
                sample.pair()
                checkout = sample.registered_checkout(sample.checkout, thread=thread)
                sample.post_catalog(checkout)
                target = {"checkoutId": checkout, "threadId": thread, "threadScope": thread, "taskId": None}
                revision = sample.get("models", checkoutId=checkout, threadId=thread)["revision"]
                marker, release = sample.replace_barrier(groups_dir(sample.checkout), directory=True,
                                                         process_args=(mutation,))
                params = {"scope": "thread", "roles": {"HOST": sample.candidates[1]}}
                with ThreadPoolExecutor(max_workers=2) as pool:
                    change = pool.submit(sample.owner_command, sample.checkout, "t3-flow.py",
                                         "group", *owner_args, "--no-send")
                    try:
                        sample.wait(marker.exists, "Group mutation must reach publication under its lock")
                        if mutation == "bootstrap":
                            self.assertEqual(len(sample.settings.load()["threads"]), 2,
                                             "The founding thread's preferences must already be copied")
                        stable = sample.settings.load()
                        saving = pool.submit(sample.write_action, "models", "save", target, revision, params)
                        sample.wait(waits.exists, "The write must wait for publication of the new binding")
                    finally:
                        release.touch()
                    group = change.result()
                    sample.assert_http_error(saving.result(), 409, expected)
                self.assertEqual(sample.settings.load(), stable)
                if mutation == "bootstrap":
                    grouped = Settings(sample.checkout, group["groupScopeId"])
                    self.assertEqual(grouped.layers(grouped.load())["thread"]["HOST"]["model"],
                                     sample.candidates[0]["model"])

    def test_preset_delete_without_a_catalog(self):
        self.settings.change({"action": "preset", "name": "Sample", "roles": {"HOST": self.candidates[0]},
                              "revision": self.settings.state()["revision"]})
        self.install_followed_profile()
        self.clock()
        target = self.model_target()
        self.post_catalog(target["checkoutId"])
        self.jump(301)
        self.pair()
        state = self.get("models", checkoutId=target["checkoutId"], threadId=THREAD)
        self.assertEqual(state["data"]["catalogStatus"], "expired")
        fields = {"operationId": str(uuid4())}
        first = self.write_action("models", "preset.delete", target, state["revision"], {"name": "Sample"}, **fields)
        self.assertEqual(first[0], 200, first[2])
        operation = first[2]["data"]["operation"]
        self.assertEqual(operation["state"], "completed")
        self.assertNotEqual(operation["result"]["revision"], state["revision"])
        previous = self.settings.load()
        self.assertNotIn("Sample", previous["presets"])
        repeated = self.write_action("models", "preset.delete", target, state["revision"],
                                     {"name": "Sample"}, **fields)
        self.assertEqual(repeated[2]["data"]["operation"], operation)
        self.assertEqual(self.settings.load(), previous)




class Locks(LockCase):
    def snapshot_write(self, target, snapshot):
        revision = self.get("retry", **target)["revision"]
        params = {"snapshotId": snapshot["id"], "label": "Renamed sample"}
        return revision, params

    def test_revoked_lease_stops_a_waiting_write(self):
        for owner in self.owners:
            with self.subTest(owner=owner), isolated_fixture(LockCase) as sample:
                lock, marker, write, fields = sample.owner_write_fixture(owner)
                before = sample.owner_inventory()
                holder = sample.hold_lock(lock)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(sample.write_action, *write, **fields)
                    try:
                        sample.wait(marker.exists, f"The write must wait for {owner}")
                        self.assertTrue(sample.control("lease.revoke", instanceId=sample.discovery["instanceId"],
                                                       lease=sample.lease)["ok"])
                    finally:
                        holder.communicate(timeout=5)
                    sample.assert_http_error(pending.result(), 409, "lease_revoked")
                self.assertEqual(sample.owner_inventory(), before)

    def test_revocation_after_the_start_does_not_interrupt(self):
        snapshot, _ = self.retry_fixture()
        marker, release = self.replace_barrier(self.store.path)
        target = self.retry_target()
        revision, params = self.snapshot_write(target, snapshot)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.write_action, "retry", "snapshot.rename", target, revision, params)
            try:
                self.wait(marker.exists, "The write must reach the first owner record replacement")
                self.assertTrue(self.control("lease.revoke", instanceId=self.discovery["instanceId"],
                                             lease=self.lease)["ok"])
            finally:
                release.touch()
            result = pending.result()
        self.assertEqual(result[0], 200, result[2])
        self.assertEqual(result[2]["data"]["operation"]["state"], "completed")
        self.assertEqual(self.store.load()["snapshots"][0]["label"], params["label"])

    def test_each_held_owner_lock_gives_busy(self):
        for owner in self.owners:
            with self.subTest(owner=owner), isolated_fixture(LockCase) as sample:
                lock, marker, write, fields = sample.owner_write_fixture(owner)
                before = sample.owner_inventory()
                holder = sample.hold_lock(lock)
                try:
                    response = sample.write_action(*write, **fields)
                    self.assertTrue(marker.exists(), f"The request must contend on {owner}")
                    sample.assert_http_error(response, 503, "busy")
                finally:
                    holder.communicate(timeout=5)
                self.assertEqual(sample.owner_inventory(), before)
