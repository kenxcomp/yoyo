"""Closing, reports, and instructions preserve the patrol lifecycle."""
from pathlib import Path
import json
import os
import re
import sys

from patrol_support import DISPATCHER, LEAD, ROOT, SCRIPTS, ZERO, PatrolFixture, values
from retirement_support import RetirementFixture, RetirementHost
import test_autonomous_panel
import native_bridge_support


class Closing(PatrolFixture, RetirementFixture):
    def test_disable_from_each_state(self):
        for state in ("active", "idle_paused", "pause", "rebind"):
            with self.subTest(state=state):
                self.boot(bound=state != "rebind")
                if state in ("idle_paused", "pause"):
                    self.pause(settled=state == "idle_paused")
                elif state == "rebind":
                    self.action(self.check(), "rebind")
                    self.create()
                out = self.disable()
                archived = Path(out["ARCHIVE_FILE"])
                self.assertTrue(archived.is_file())
                self.assertTrue(Path(out["REPORT_FILE"]).is_file())
                self.assertTrue(Path(out["HTML_REPORT_FILE"]).is_file())
                self.assertEqual(self.host.schedules, {})
                self.assertEqual(out["SCHEDULE_CLEANUP_STATUS"], "deleted" if self.schedule else "none")
                for path in (self.session_path, archived):
                    row = json.loads(path.read_text())
                    self.assertEqual(row["status"], "disabled")
                    self.assertNotIn("patrolOperation", row)
                    self.assertEqual(row["schedule"]["cleanupStatus"],
                                     "deleted" if self.schedule else "none")
                    if state == "idle_paused":
                        self.assertEqual(row["patrolState"], state)
                        self.assertEqual(len(row["idleHeartbeats"]), 1)
                before = self.session_path.read_bytes(), archived.read_bytes()
                self.refuse(self.raw_check())
                self.refuse(self.auto_raw("resolve-pending", *self.slot, "--lead", self.lead,
                                          "--id", "PD-001", "--evidence", "Resolved"))
                self.assertEqual((self.session_path.read_bytes(), archived.read_bytes()), before)
                self.close(self.gid)

    def test_group_close_and_an_operation(self):
        self.boot()
        close = [sys.executable, "-B", SCRIPTS / "t3-flow.py", "group", "close",
                 "--group", self.gid, "--lead", self.lead]
        force = ["--force", "--reason", "The branch ends"]
        body = self.reading(self.observe())
        with self.barrier(body) as finish:
            child = self.lock_barrier(self.group_path.with_suffix(".lock"), "t3-flow.py", *close[3:], *force)
            child.release_child()
            self.action(self.json_output(finish()), "pause")
            result = child.finish(released=True)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("disable", result.stderr)
        for flags in ([], force):
            with self.subTest(force=bool(flags)):
                out = self.run_cli([*close, *flags])
                self.assertNotEqual(out.returncode, 0, out.stdout)
                self.assertIn("disable", out.stderr)
        self.disable()
        self.json_output(self.run_cli([*close, *force]))

        self.boot()
        body = self.reading(self.observe())
        self.close(self.gid)
        before = self.session_path.read_bytes()
        self.refuse(self.raw_check(body))
        self.assertEqual(self.session_path.read_bytes(), before)
        self.delete()

    def test_retirement_of_paused_and_unbound_schedules(self):
        self.boot()
        self.pause()
        self.host = RetirementHost()
        self.host.add(LEAD, worktreePath=str(self.repo), branch="main")
        self.host.add(DISPATCHER, worktreePath=str(self.repo), branch="main")
        self.host.say("Retire this Coordinator")
        self.host.schedule(self.schedule, title=f"Patrol {self.sid}", enabled=False)
        accept = f"session_enabled:{self.sid}"
        for owner, code, title in (
            (LEAD, "schedule_unknown", f"Patrol {self.sid}"),
            (LEAD, "schedule_unknown", None),
            ("former-lead", "schedule_foreign", f"Patrol {self.sid}"),
        ):
            with self.subTest(owner=owner, title=title):
                fields = {} if title is None else {"title": title}
                self.host.schedule("unbound", thread=owner, **fields)
                self.assertIn((code, "unbound"), self.blocked(accept))
                self.host.schedules.pop()
        self.edit_group(lambda group: group["previousLeads"].append({"threadId": "former-lead"}))
        self.assertIn(("schedule_foreign", self.sid), self.blocked(accept))
        self.edit_group(lambda group: group["previousLeads"].clear())
        self.approve(accept)
        _, answer = self.drive(until="delete-schedule")
        action = answer["action"]
        self.assertEqual(action["tool"], "delete_scheduled_task")
        self.assertEqual(action["args"]["scheduledTaskId"], self.schedule)
        self.assertEqual(self.perform(action), "ok")
        disabled = self.next("ok")["action"]
        self.assertEqual(disabled["step"], "disable-session")
        self.assertEqual(self.perform(disabled), "ok")
        self.assertEqual(self.state()["schedule"]["cleanupStatus"], "deleted")
        self.assertEqual(self.host.schedules, [])
        self.assertEqual(self.next("ok")["action"]["step"], "close-group")


class Records(PatrolFixture):
    panel_command = test_autonomous_panel.AutonomousPanel.panel_command
    serve = test_autonomous_panel.AutonomousPanel.serve
    request = test_autonomous_panel.AutonomousPanel.request
    api = test_autonomous_panel.AutonomousPanel.api

    def setUp(self):
        super().setUp()
        self.env = os.environ.copy()

    def test_schema_and_separate_heartbeats(self):
        self.boot()
        self.record_patrol()
        history = self.state()["patrols"]
        self.pause()
        data = self.state()
        schema = json.loads((ROOT / "references/autonomous-state.schema.json").read_text())
        properties = schema["properties"]
        self.assertFalse(data.keys() - properties.keys())
        self.assertEqual(properties["patrolState"]["enum"], ["active", "idle_paused"])
        self.assertEqual(data["patrols"], history)
        self.assertEqual(len(data["idleHeartbeats"]), 1)
        hb, = data["idleHeartbeats"]
        self.assertEqual(hb["counts"], ZERO)
        self.assertTrue(hb["at"])
        self.assertEqual(self.auto("status", *self.slot)["PATROL_COUNT"], "1")
        for args in (
            [*self.scope, "--session", "another-session"],
            ["--group", "unknown-group", *self.slot[2:]],
            [*self.slot[:2], "--target-ref", "refs/heads/other", *self.slot[4:]],
            self.slot[:-2],
        ):
            with self.subTest(identity=args):
                before = self.session_path.read_bytes()
                self.refuse(self.raw_check(args=args))
                self.assertEqual(self.session_path.read_bytes(), before)
        before = self.session_path.read_bytes()
        refusal = self.auto_raw("patrol-check", *self.slot, "--lead", self.lead, "--file", "-", data="{")
        self.refuse(refusal)
        self.assertEqual(self.session_path.read_bytes(), before)

    def test_views_show_state_heartbeats_and_resolution(self):
        self.boot()
        pid = self.queue()["PENDING_ID"]
        resolved = self.json_output(self.auto_raw("resolve-pending", *self.slot, "--lead", self.lead,
                                            "--id", pid, "--evidence", "Access verified"))
        self.assertTrue(resolved.get("resolved"), "resolution must be persisted before rendering")
        self.pause()
        with self.serve("--session", self.sid) as url:
            state = self.api(url)
            self.assertEqual(state["session"]["patrolState"], "idle_paused")
            self.assertEqual(state["idleHeartbeats"], self.state()["idleHeartbeats"])
            self.assertEqual(state["pendingDecisions"][0]["resolutionEvidence"], "Access verified")
        report = self.disable()
        exported = self.state()["idleHeartbeats"][0]
        for key in ("REPORT_FILE", "HTML_REPORT_FILE"):
            with self.subTest(view=key):
                text = Path(report[key]).read_text()
                for label in ("空闲暂停", "发现空闲", self.schedule, "未完成任务", "待决策", "未完成命令",
                              "待处理投递", "未合并 PR", "已处理", "处理依据", "Access verified"):
                    self.assertIn(label, text)
                self.assertIn(exported["at"][:10], text)
                self.assertNotIn("已安全暂停等待用户介入", text)

    def test_old_records_read_as_active(self):
        self.boot()
        for status in ("live", "archive", "standalone golden"):
            with self.subTest(status=status):
                if status == "standalone golden":
                    fixtures = ROOT / "tests/fixtures/standing"
                    old = (fixtures / "historical-archive.json").read_bytes()
                    sid = json.loads(old)["sessionId"]
                    scope = ["--scope", "standing-archive-fixture", "--session", sid]
                    live = Path(self.auto("path", *scope)["STATE_FILE"])
                    archived = live.parent.parent / "archive" / (sid + ".json")
                    archived.parent.mkdir(parents=True, exist_ok=True)
                    archived.write_bytes(old)
                    report = self.okay(self.auto_raw("report", *scope, "--stdout"))
                    self.assertEqual(report.encode(), (fixtures / "historical-report.md").read_bytes())
                    self.assertEqual(archived.read_bytes(), old)
                    continue
                files = [self.session_path]
                if status == "archive":
                    closed = self.disable()
                    files.append(Path(closed["ARCHIVE_FILE"]))
                for path in files:
                    self.mutate(path, lambda row: [row.pop(key, None) for key in
                                ("patrolState", "patrolOperation", "idleHeartbeats")])
                before = [path.read_bytes() for path in files]
                if status == "live":
                    self.assertEqual(self.auto("status", *self.slot).get("PATROL_STATE"), "active")
                    self.assertEqual(self.show_record(*self.slot)["PATROL_STATE"], "active")
                with self.serve("--session", self.sid) as url:
                    state = self.api(url)
                    self.assertEqual(state["session"].get("patrolState"), "active")
                    self.assertNotIn("idleHeartbeats", state)
                report = self.okay(self.auto_raw("report", *self.slot, "--stdout"))
                self.assertIn("巡检中", report)
                page = values(self.okay(self.run_cli([sys.executable, "-B", SCRIPTS / "t3-autonomous-panel.py",
                                                       "snapshot", "--session", self.sid])))
                self.assertIn("巡检中", Path(page["HTML_REPORT_FILE"]).read_text())
                with native_bridge_support.isolated_fixture(native_bridge_support.BridgeCase) as bridge:
                    bridge.bridge_env["T3_AUTONOMOUS_STATE_DIR"] = self.env["T3_AUTONOMOUS_STATE_DIR"]
                    bridge.start_bridge()
                    bridge.pair()
                    checkout = bridge.registered_checkout(self.repo)
                    rows = bridge.get("audit", checkoutId=checkout)["data"]["sessions"]
                    row = next(row for row in rows if row["sessionId"] == self.sid)
                    self.assertEqual(row.get("patrolState"), "active")
                self.assertEqual([path.read_bytes() for path in files], before)


class Prompt(PatrolFixture):
    def test_stored_prompt_is_replaced_in_place(self):
        self.boot()
        text = (ROOT / "references/autonomous-mode-protocol.md").read_text()
        new = grouped_prompt(text)
        self.assertIn("patrol-check", new, "stored grouped prompt must include the check")
        original_id = self.schedule
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.update(enabled=enabled, prompt="Previous grouped prompt")
                out = self.auto("enable", *self.scope, "--target-branch", "main")
                self.assertEqual(out["ALREADY_ACTIVE"], "1")
                self.assertEqual(out["SCHEDULED_TASK_ID"], original_id)
                self.update(prompt=new)
                self.update(prompt=new)
                self.assertEqual(list(self.host.schedules), [original_id])
                schedule = self.host.schedules[original_id]
                self.assertEqual(schedule["prompt"], new)
                self.assertEqual(schedule["enabled"], enabled)


def grouped_prompt(text):
    section = re.split(r"^#{1,6} .*?\b3B\b", text, maxsplit=1, flags=re.M)
    if len(section) == 2:
        block = re.search(r"^```text\n(.*?)^```", section[1], flags=re.M | re.S)
        if block:
            return block[1]
    return ""


class Documents(PatrolFixture):
    def test_documents_name_the_steps_and_the_limit(self):
        protocol = (ROOT / "references/autonomous-mode-protocol.md").read_text()
        prompt = grouped_prompt(protocol)
        with self.subTest(section="grouped prompt"):
            self.assertRegex(prompt, r"(?s)record-patrol.*patrol-check")
        for file, markers in (
            ("references/autonomous-mode-protocol.md",
             ("patrol-check", "resolve-pending", "autonomousPatrol", "PATROL_STATE")),
            ("skills/t3-autonomous-mode/SKILL.md", ("patrol-check", "autonomousPatrol")),
            ("skills/t3-branch-coordinator/SKILL.md", ("patrol-check", "autonomousPatrol")),
            ("skills/t3-branch-dispatcher/SKILL.md", ("autonomousPatrol", "group notify")),
            ("references/standing-rules.md", ("patrolState",)),
            ("references/native-ui-bridge.md", ("patrolState",)),
            ("README.md", ("idle",)),
            ("README_CN.md", ("空闲",)),
        ):
            for marker in markers:
                with self.subTest(file=file, marker=marker):
                    self.assertIn(marker, (ROOT / file).read_text())
        for heading in ("Accepted limit", "Stored prompts", "Rollback"):
            with self.subTest(heading=heading):
                match = re.search(rf"^#+[^\n]*{heading}[^\n]*\n(.*?)(?=^#+ |\Z)",
                                  protocol, flags=re.M | re.S)
                self.assertIsNotNone(match, heading)
                if heading == "Accepted limit":
                    for marker in ("pull request", "receipt", "by hand"):
                        self.assertIn(marker, match[1])


class Preserved(PatrolFixture):
    def test_sessions_without_an_operation_get_no_key(self):
        self.boot(bound=False, enable=False)
        self.assertFalse(self.session_path.exists())
        self.assertNotIn("autonomousPatrol", self.submit_cli("absent", lead=self.lead))
        self.assertFalse(self.session_path.exists())
        self.auto("enable", "--coordinator", "standalone", "--target-branch", "main")
        self.assertNotIn("autonomousPatrol", self.submit_cli("standalone", lead=self.lead))
        self.assertFalse(self.session_path.exists())
        self.sid = self.auto("enable", *self.scope, "--target-branch", "main")["SESSION_ID"]
        self.assertNotIn("autonomousPatrol", self.submit_cli("active", lead=self.lead))
        self.disable()
        before = self.session_path.read_bytes()
        self.assertNotIn("autonomousPatrol", self.submit_cli("disabled", lead=self.lead))
        self.assertEqual(self.session_path.read_bytes(), before)
        secondary = self.bootstrap(lead="other-stream", extra=("--stream", "other", "--pr-prefix", "[Other]"))
        secondary_scope = ["--group", secondary, "--target-ref", "refs/heads/main"]
        self.auto("enable", *secondary_scope, "--target-branch", "main")
        self.assertNotIn("autonomousPatrol", self.submit_cli("other-stream-running", lead=self.lead))
        self.assertEqual(self.session_path.read_bytes(), before)

    def test_bind_schedule_still_refuses_another_id(self):
        self.boot()
        before = self.session_path.read_bytes()
        out = self.auto_raw("bind-schedule", *self.slot, "--scheduled-task-id", "different-schedule")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(self.session_path.read_bytes(), before)
        self.assert_single_running()
