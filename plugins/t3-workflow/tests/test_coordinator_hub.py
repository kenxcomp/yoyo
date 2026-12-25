"""Black-box Coordinator Hub discovery, damage isolation, and panel tests."""
import http.client
import json
import os
import re
import signal
import shutil
import time
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from coordinator_hub_support import FALLBACK, OLD_MESSAGE, SCRIPT, HubFixture, Panel, ago
from sidebar_support import DISPATCHER, TASK, git_snapshot, group_store
from communication import continuation, drift, groups, reconcile, transport


LAUNCH_HARNESS = """
import json
import runpy
import subprocess
import sys
import webbrowser

log, script, *args = sys.argv[1:]
sys.argv = [script, *args]
popen = subprocess.Popen

def record(event, value):
    with open(log, "a", encoding="utf-8") as handle:
        print(json.dumps([event, value]), file=handle)

def launch(*args, **kwargs):
    child = popen(*args, **kwargs)
    if kwargs.get("start_new_session"):
        record("server", child.pid)
    return child

def browser(url, *args, **kwargs):
    record("browser", url)
    return True

subprocess.Popen = launch
webbrowser.open = browser
runpy.run_path(script, run_name="__main__")
"""

class HubIntegration(HubFixture):
    def test_discovery_deduplicates_worktrees_and_ignores_absent_repositories(self):
        link = "t3-thread://v2/sample/lead"
        self.bootstrap(extra=("--lead-link", f"[Sample]({link})"))
        other = self.new_repo("copper")
        other_link = "t3-thread://v2/sample/other"
        self.bootstrap(repo=other, lead="other", extra=("--lead-link", f"[Other]({other_link})"))
        alias = self.tmp / "alias"
        self.run_process(["git", "worktree", "add", "-q", "--detach", alias], self.repo)
        empty = self.new_repo("empty")
        folder = self.tmp / "--directory"
        folder.mkdir()
        roots = [self.repo, alias, self.repo, other, empty, folder, self.tmp / "missing"]
        with self.subTest(mode="explicit"):
            with self.server(self.input(roots)) as panel:
                view = panel.state(self)
                self.assertFalse(view["partial"])
                self.assertEqual(view["notices"], [])
                self.assertCountEqual([row["link"] for row in view["coordinators"]], [link, other_link])
        with self.subTest(mode="implicit"):
            self.assertIn("1 个空闲协调器", self.invoke("digest").stdout)

    def test_invalid_input_is_refused_without_echo(self):
        secret = "bad-value-do-not-echo"
        cases = [
            "{",
            '{"version":1,"version":1,"roots":[]}',
            json.dumps({"version": 1, "roots": [secret]}),
            json.dumps({"version": 1, "roots": [], "extra": secret}),
            json.dumps(self.input([str(self.repo)] * 201)),
            " " * (1024 * 1024) + '{"version":1,"roots":[]}',
            json.dumps(self.input(["/" + "汉" * 1500] * 140), ensure_ascii=False),
        ]
        for i, payload in enumerate(cases):
            with self.subTest(case=i):
                process = self.invoke("digest", "--input", "-", payload=payload, expected=2)
                self.assertEqual(process.stdout, "")
                self.assertRegex(process.stderr, r"^t3-coordinator-hub: [^\n]+\n$")
                self.assertNotIn(secret, process.stderr)
                self.assertNotIn(str(self.tmp), process.stderr)

    def test_damage_and_failed_coverage_leave_healthy_roots_visible(self):
        healthy = self.new_repo("healthy")
        good = self.bootstrap(repo=healthy, lead="healthy-lead")
        self.question(good, repo=healthy)
        gid = self.bootstrap()
        flow_path = self.live_flow(gid, stage=3)
        group_path = self.group_file(gid)
        for source in ("group-json", "flow-json", "missing-worktree", "unsafe-groups"):
            with self.subTest(source=source):
                path = group_path if source == "group-json" else flow_path
                before = path.read_bytes()
                directory = group_path.parent
                mode = directory.stat().st_mode & 0o777
                try:
                    if source in ("group-json", "flow-json"):
                        path.write_text("{", encoding="utf-8")
                    elif source == "unsafe-groups":
                        directory.chmod(0o777)
                    else:
                        self.assertFalse(self.worktree.exists())
                    with self.server(self.input([self.repo, healthy])) as panel:
                        view = panel.state(self)
                        self.assertEqual(view["status"], "ready")
                        self.assertTrue(view["partial"])
                        self.assertEqual(len(view["notices"]), 1)
                        self.assertEqual([row["repo"] for row in view["decisions"]], ["healthy"])
                        if source == "flow-json":
                            row, = [row for row in view["coordinators"] if row["repo"] == "repo"]
                            self.assertEqual(row["state"], "unknown")
                            self.assertIsNone(row["track"])
                finally:
                    directory.chmod(mode)
                    path.write_bytes(before)
        directory = group_path.parent
        mode = directory.stat().st_mode & 0o777
        try:
            directory.chmod(0o777)
            with self.subTest(source="all failed"), self.server() as panel:
                view = panel.state(self)
                self.assertEqual(view["status"], "unavailable")
                self.assertEqual(view["notices"], ["repo：暂时无法读取"])
        finally:
            directory.chmod(mode)

    def test_D5_damaged_group_neighbors_leave_healthy_group_visible(self):
        groups = []
        for stream in ("first", "second"):
            lead = "lead-" + stream
            group = self.bootstrap(lead=lead, extra=(
                "--stream", stream, "--lead-link", f"[{stream}](t3-thread://v2/sample/{lead})",
            ))
            self.question(group, stream)
            groups.append(group)
        first, second = sorted(groups, key=self.group_file)
        path = self.group_file(first)
        healthy = self.group(second)
        healthy_link = "t3-thread://v2/sample/" + healthy["leadThreadId"]

        def remove_outbox_id(record):
            item, = [o for o in record["outbox"] if o["kind"] == "notification.deliver"]
            self.assertTrue(transport.is_actionable_outbox_debt(record, item))
            del item["outboxId"]

        for damage in (remove_outbox_id, lambda g: g.update(notifications=[])):
            with self.subTest(damage=damage.__name__), self.changed(path, damage):
                output = self.invoke("digest", "--input", self.file(self.input())).stdout
                self.assertEqual(output.count("repo：部分记录暂时无法读取"), 1)
                self.assertEqual(output.count(healthy_link), 2, "healthy decision and progress links must both survive")
                self.assertIn(FALLBACK, output)
                self.assertIn("待你答复", output.split("整体进度", 1)[1])

    def test_D5_damaged_notification_does_not_discard_healthy_question_or_debt(self):
        gid = self.bootstrap(extra=("--stream", "first"))
        for name in ("damaged", "healthy"):
            self.question(gid, name)
        other = self.bootstrap(lead="other-lead", dispatcher="other-dispatcher", extra=("--stream", "second"))
        self.question(other, "other")
        path = self.group_file(gid)

        def damage(record):
            record["notifications"]["note-damaged"]["summary"] = []
            for item in record["outbox"]:
                if item["kind"] == "notification.deliver":
                    item["createdAt"] = ago(30)
        with self.changed(path, damage) as record:
            self.assertTrue(any(transport.is_actionable_outbox_debt(record, item)
                                for item in record["outbox"] if item["createdAt"] < ago(20)))
            with self.subTest(surface="digest"):
                output = self.hub("digest")
                self.assertIn(OLD_MESSAGE, output)
                self.assertEqual(output.count("repo：部分记录暂时无法读取"), 1)
            with self.subTest(surface="api"), self.server() as panel:
                view = panel.state(self)
                self.assertEqual(view["notices"], ["repo：部分记录暂时无法读取"])
                questions = [d["original"]["question"] if d["original"] else None for d in view["decisions"]]
                self.assertCountEqual(questions, [None, "Choose healthy", "Choose other"])
                self.assertEqual(view["coordinators"][0]["problems"], [OLD_MESSAGE])

    def test_D5_malformed_convergence_cannot_hide_a_question(self):
        gid = self.bootstrap(lead="primary-lead", extra=("--stream", "primary"))
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        flow_path = self.live_flow(gid, event="decision.required")
        meta = dict(self.launch_payload()["meta"], taskThreadId="worker")
        self.run_process(["bash", SCRIPT.parent / "t3-workflow-state.sh", "init"], self.worktree,
                         data=json.dumps({"taskMeta": meta}))
        self.question(gid, "tentatively-closing")
        self.question(gid, "independent", task="other-task")
        other = self.bootstrap(lead="other-lead", dispatcher="other-dispatcher", extra=("--stream", "other"))
        self.question(other, "other")
        receipt = self.receipt(gid, flow_path, "blocked-candidate")
        observation = {"runId": "candidate", "status": "completed", "idle": True,
                       "triggerSource": "user", "assistantMessages": ["No attestation"]}
        arguments = dict(group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
                         receipt_id=receipt["receiptId"], run_observation=observation)
        result = reconcile.reconcile_receipt(self.repo, **arguments)
        self.assertEqual(result["action"], "confirm_required")
        self.submit(gid, "confirmation", "reconcile.confirm",
                    confirmDecisionId=result["confirmDecisionId"], receiptId=receipt["receiptId"],
                    payloadDigest=receipt["payloadDigest"], observedRunId="candidate",
                    expectedHeadSha=receipt["event"]["head"])
        self.claim(gid, "confirmation")
        with self.assertRaisesRegex(RuntimeError, "simulated crash after flow commit"):
            reconcile.reconcile_receipt(self.repo, confirm_command_id="confirmation",
                                        _simulate_crash_after_flow=True, **arguments)
        convergence = json.loads(flow_path.read_text())["pendingGroupConvergence"]
        self.assertIn("tentatively-closing",
                      group_store.extract_convergence_targets(convergence, TASK)["closingWorkerDids"])
        self.assertEqual(self.group(gid)["decisions"]["tentatively-closing"]["status"], "open")

        def age(group):
            next(o for o in group["outbox"] if o["kind"] == "notification.deliver")["createdAt"] = ago(30)

        def damage_action(flow):
            flow["pendingGroupConvergence"]["groupActions"]["closeDecisions"][0]["action"] = []

        def damage_confirmation(flow):
            flow["pendingGroupConvergence"]["confirmSettlement"].update(
                supersededWorkerDecisionId="independent")

        with self.changed(self.group_file(gid), age):
            with self.subTest(case="valid closing evidence"):
                questions = [row["question"] for row in self.pending()["decisions"]]
                self.assertIn("Choose independent", questions)
                self.assertNotIn("Choose tentatively-closing", questions)
            for damage in (damage_action, damage_confirmation):
                with self.changed(flow_path, damage):
                    with self.subTest(damage=damage.__name__, surface="digest"):
                        output = self.hub("digest")
                        self.assertIn(OLD_MESSAGE, output)
                        self.assertEqual(output.count("repo：部分记录暂时无法读取"), 1)
                    with self.subTest(damage=damage.__name__, surface="api"), self.server() as panel:
                        view = panel.state(self)
                        questions = [row["original"]["question"] for row in view["decisions"] if row["original"]]
                        if damage == damage_action:
                            self.assertIn("Choose tentatively-closing", questions)
                        self.assertIn("Choose independent", questions)
                        self.assertIn("Choose other", questions)
                        self.assertTrue(any(OLD_MESSAGE in row["problems"] for row in view["coordinators"]))
                        self.assertEqual(view["notices"], ["repo：部分记录暂时无法读取"])

    def test_D5_corrupt_cleanup_and_wake_fields_preserve_independent_facts(self):
        gid = self.bootstrap(lead="cleanup-lead", extra=("--stream", "cleanup"))
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        self.live_flow(gid, event="task.completed")
        meta = dict(self.launch_payload()["meta"], taskThreadId="worker")
        self.run_process(["bash", SCRIPT.parent / "t3-workflow-state.sh", "init"], self.worktree,
                         data=json.dumps({"stage": "completed", "taskMeta": meta}))
        run = self.start_cleanup(gid)
        publication = self.cleanup_receipt(gid, run, from_dispatcher=False)
        receipt_path = Path(publication["receiptPath"])
        self.question(gid, "healthy")
        other = self.bootstrap(lead="other-lead", dispatcher="other-dispatcher", extra=("--stream", "other"))
        self.question(other, "other")
        receipt_id = receipt_path.stem
        result_sentence = "任务结果还没有更新到进度中"

        def age_message(group):
            for item in group["outbox"]:
                if item["kind"] == "notification.deliver":
                    item["createdAt"] = ago(30)

        def wake_in_drift():
            report = drift.compute_group_drift(self.repo, self.group(gid))
            return any(d["code"] == "worker_wake_unacked" for t in report["taskDrifts"].values()
                       for d in t["drifts"])

        def check(surface, damaged, wake):
            if surface == "digest":
                output = self.hub("digest")
                self.assertEqual(output.count("repo：部分记录暂时无法读取"), int(damaged))
                self.assertIn(OLD_MESSAGE, output)
                self.assertEqual(result_sentence in output, wake)
            else:
                with self.server() as panel:
                    view = panel.state(self)
                    self.assertCountEqual([d["original"]["question"] for d in view["decisions"]],
                                          ["Choose healthy", "Choose other"])
                    self.assertEqual(view["notices"], ["repo：部分记录暂时无法读取"] if damaged else [])
                    problems = [problem for row in view["coordinators"] for problem in row["problems"]]
                    self.assertIn(OLD_MESSAGE, problems)
                    self.assertEqual(result_sentence in problems, wake)

        with self.changed(self.group_file(gid), age_message):
            with self.changed(receipt_path, lambda r: r.update(recordedAt=ago(30))) as receipt:
                self.assertTrue(continuation.cleanup_needs_worker_wake(receipt))
                self.assertTrue(wake_in_drift())
                for surface in ("digest", "api"):
                    with self.subTest(surface=surface, record="unacknowledged"):
                        check(surface, damaged=False, wake=True)
                wake = transport.canonical_wake_tuple(self.group(gid), task_id="task", receipt_id=receipt_id,
                                                      receipt_data=receipt, is_cleanup=True)
                ack = continuation.write_wake_ack(
                    self.repo, group_id=gid, task_id="task", receipt_id=receipt_id,
                    receipt_digest=wake["receiptDigest"], target_thread=wake["threadId"],
                    epoch=wake["epoch"], client_request_id=wake["clientRequestId"], via="host",
                )
                self.assertTrue(ack["acked"])
                self.assertFalse(wake_in_drift())
                for surface in ("digest", "api"):
                    with self.subTest(surface=surface, record="acknowledged"):
                        check(surface, damaged=False, wake=False)
                mutations = [(receipt_path, f) for f in ("source", "status")]
                mutations += [(Path(ack["path"]), f) for f in
                              ("receiptDigest", "targetThreadId", "epoch", "clientRequestId")]
                for path, field in mutations:
                    with self.changed(path, lambda record: record.update({field: []})):
                        for surface in ("digest", "api"):
                            with self.subTest(surface=surface, record=path.name.split("-")[0], field=field):
                                check(surface, damaged=True, wake=False)

    def test_D14_screening_examples_in_titles_and_supplied_texts(self):
        cases = [
            ("请查看/Users/sample/a.md", "请查看（路径）", False),
            ("See /项目/资料/a.md", "See （路径）", False),
            ("登录/注册/找回密码", "登录/注册/找回密码", True),
            ("支持 登录/注册", "支持 登录/注册", True),
            ("读取.trellis/tasks/sample/prd.md", "读取（路径）", False),
            ("feat/coordinator-hub", "feat/coordinator-hub", True),
            ("release/1.2", "release/1.2", True),
            ("/t3-coordinator-hub", "/t3-coordinator-hub", True),
            ("/api/src/main.py", "（路径）", False),
            ("/api/state", "/api/state", True),
            ("/api/v1/users/{id}", "/api/v1/users/{id}", True),
            ("a1" * 20, "（已隐藏）", False),
            ("my-very-long-sample-repository-2026", "my-very-long-sample-repository-2026", True),
            ("ghp_sampleCredential9", "（已隐藏）", False),
            ("token=sampleCredential9", "token=（已隐藏）", False),
            ("请确认第2项方案并告知是否可以继续处理这批已经整理完的测试记录",
             "请确认第2项方案并告知是否可以继续处理这批已经整理完的测试记录", True),
            ("src/sample/a.py", "src/sample/a.py", True),
            ("中文/项目/资料/a.md", "中文/项目/资料/a.md", True),
        ]
        gid = self.bootstrap()
        self.question(gid, "pick")
        self.launch_v2_record(gid)
        workflow = self.repo.parent / "title-fixture"
        self.worktree = workflow
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", workflow], self.repo)
        self.flow_record(f"group-{gid}", gid=gid)
        argv = ["bash", SCRIPT.parent / "t3-workflow-state.sh"]
        meta = dict(self.launch_payload()["meta"], taskThreadId="worker", taskTitle="Screening fixture")
        self.run_process(argv + ["init"], workflow, data=json.dumps({"taskMeta": meta}))
        self.forget_launch(gid)
        for raw, screened, kept in cases:
            self.run_process(argv + ["patch", "--json", json.dumps({"taskMeta": {"taskTitle": raw}})], workflow)
            self.assertEqual(json.loads(self.run_process(argv + ["show"], workflow))["taskMeta"]["taskTitle"], raw)
            with self.subTest(title=raw, surface="digest"):
                output = self.hub("digest")
                plain = re.sub(r"\\([^\w\s])", r"\1", output)
                self.assertIn(screened, plain)
                if not kept:
                    self.assertNotIn(raw, plain)
            with self.subTest(title=raw, surface="api"), self.server() as panel:
                row, = panel.state(self)["decisions"]
                self.assertEqual(row["title"], screened)
            text = {"key": "a" * 64, "question": "请确认 " + raw, "recommendation": "请先确认"}
            with self.subTest(text=raw):
                result = self.invoke("pending", "--input", "-", expected=0 if kept else 2,
                                     payload=json.dumps(self.input(texts=[text])))
                if not kept:
                    self.assertNotIn(raw, result.stderr)

    def test_digest_caps_whole_decisions_and_distinguishes_link_targets(self):
        lead = "sample-lead"
        target = "t3-thread://v2/sample/" + lead
        gid = self.bootstrap(lead=lead, extra=("--lead-link", f"[Sample]({target})"))
        for number in range(12):
            self.question(gid, "question-%02d" % number)
        path = self.group_file(gid)
        for candidate in (target, "t3-thread://v2/sample/old-lead",
                          "t3-thread://v2/sample/%73ample-lead", target + "?query=1"):
            with self.changed(path, lambda g: g.update(leadLink=f"[Sample]({candidate})")):
                with self.subTest(surface="digest", target=candidate):
                    output = self.hub("digest")
                    self.assertLessEqual(len(output), 8000)
                    self.assertEqual(output.count(FALLBACK), 10)
                    self.assertIn("另有 2 项待答复未列出", output)
                    if candidate == target:
                        self.assertIn(f"[打开 Coordinator]({target})", output)
                    else:
                        self.assertIn("请在 T3 侧边栏打开对应的 Coordinator。", output)
                        self.assertNotIn(candidate, output)
                with self.subTest(surface="api", target=candidate), self.server() as panel:
                    self.assertEqual({row["link"] for row in panel.state(self)["decisions"]},
                                     {target if candidate == target else None})

    def test_read_only_while_existing_record_locks_are_held(self):
        gid = self.bootstrap()
        self.question(gid)
        self.launch_v2_record(gid)
        before = git_snapshot(self.repo)
        locks = sorted((self.repo / ".git").rglob("*.lock"))
        self.assertTrue(locks)
        with self.hold_locks(locks):
            for mode in ("pending", "digest"):
                with self.subTest(mode=mode):
                    self.hub(mode)
                    self.assertEqual(git_snapshot(self.repo), before)
            with self.subTest(mode="serve"), self.server() as panel:
                for _ in range(3):
                    self.assertEqual(len(panel.state(self)["decisions"]), 1)
                    self.assertEqual(git_snapshot(self.repo), before)

    def test_server_http_boundary_and_refresh(self):
        gid = self.bootstrap()
        with self.server() as panel:
            origin = "http://" + panel.url.netloc
            for headers, token, expected in [
                ([], True, 200), ([("Origin", origin)], True, 200),
                ([("Origin", "http://example.invalid")], True, 403),
                ([("Origin", origin), ("Origin", origin)], True, 403),
                ([("Host", "example.invalid")], True, 403),
                ([("Host", panel.url.netloc), ("Host", panel.url.netloc)], True, 403),
                ([], False, 403), ([], "wrong-token", 403),
            ]:
                with self.subTest(headers=headers, token=token):
                    self.assertEqual(panel.request(headers=headers, token=token)[0], expected)
            for path in ("/api/action", "/api/state", "/absent"):
                with self.subTest(post=path):
                    self.assertEqual(panel.request(path, method="POST",
                                                   headers=[("Content-Length", "1000000")])[0], 405)
            self.assertEqual(panel.request("/absent")[0], 404)
            for path in ("/", "/style.css", "/app.js"):
                status, headers, _ = panel.request(path, token=False)
                self.assertEqual(status, 200)
                self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
                self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(panel.state(self)["decisions"], [])
            self.question(gid)
            self.assertEqual(len(panel.state(self)["decisions"]), 1)

    def test_original_is_private_and_empty_partial_has_distinct_copy(self):
        with self.subTest(case="complete empty"):
            self.assertIn("全部已处理，暂无待你答复", self.hub("digest"))
        gid = self.bootstrap()
        raw = "Use /Users/sample/private.txt @person <img src=x>"
        self.question(gid, summary=raw)
        with self.subTest(case="private channels"):
            self.assertEqual(self.pending()["decisions"][0]["question"], raw)
            output = self.hub("digest")
            self.assertNotIn(raw, output)
            self.assertIn(FALLBACK, output)
            with self.server() as panel:
                row, = panel.state(self)["decisions"]
                self.assertEqual(row.pop("original")["question"], raw)
                self.assertNotIn("/Users/sample", json.dumps(row))
        self.group_file(gid).write_text("{", encoding="utf-8")
        with self.subTest(case="partial empty"):
            self.assertIn("暂时没有找到待答复的问题，部分项目未能读取。", self.hub("digest"))

    def test_hanging_git_is_reaped_after_timeout_and_refresh_recovers(self):
        slow = self.new_repo("slow")
        self.bootstrap(repo=slow, lead="slow-lead")
        self.bootstrap()
        body = self.input([slow, self.repo])
        with self.hanging_git(slow) as (pid_file, blocked), self.server(body) as panel:
            started = time.monotonic()
            view = panel.state(self)
            self.assertLess(time.monotonic() - started, 14, "hung Git must be bounded by the scan deadline")
            self.assertEqual(view["status"], "ready")
            self.assertTrue(view["partial"])
            self.assertEqual(view["notices"], ["slow：暂时无法读取"])
            self.assertEqual([row["repo"] for row in view["coordinators"]], ["repo"])
            self.assertTrue(pid_file.exists(), "fake Git must have been invoked")
            self.assert_process_gone(int(pid_file.read_text()))
            blocked.unlink()
            view = panel.state(self)
            self.assertFalse(view["partial"])
            self.assertCountEqual([row["repo"] for row in view["coordinators"]], ["repo", "slow"])

    def test_D12_server_signals_leave_no_hanging_git(self):
        self.bootstrap()
        for termination in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=termination), self.hanging_git(self.repo) as (pid_file, _):
                with self.server() as panel, ThreadPoolExecutor(max_workers=1) as executor:
                    result = executor.submit(panel.request)
                    deadline = time.monotonic() + 4
                    while not pid_file.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(pid_file.exists(), "authorized refresh must reach fake Git")
                    pid = int(pid_file.read_text())
                    panel.process.send_signal(termination)
                    panel.process.wait(timeout=4)
                    self.assert_process_gone(pid)
                    # Disconnect or a final error response are both acceptable during termination.
                    try:
                        result.result(timeout=4)
                    except (OSError, http.client.HTTPException):
                        pass

    def test_concurrent_refreshes_share_result_during_atomic_writer_update(self):
        gid = self.bootstrap()
        before = git_snapshot(self.repo)
        with self.hanging_git(self.repo, releasable=True) as (pid_file, blocked), self.server() as panel:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(panel.state, self)
                deadline = time.monotonic() + 4
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(pid_file.exists(), "first scan must be blocked in its Git probe")
                self.assertEqual(git_snapshot(self.repo), before)
                second = executor.submit(panel.state, self)
                try:
                    self.question(gid, "concurrent-writer")
                    after_writer = git_snapshot(self.repo)
                    self.assertNotEqual(after_writer, before)
                finally:
                    blocked.unlink()
                result = first.result(timeout=14)
                self.assertEqual(result, second.result(timeout=14))
                self.assertEqual([d["original"]["question"] for d in result["decisions"]],
                                 ["Choose concurrent-writer"])
                self.assertEqual((pid_file.with_suffix(".probes")).read_text().splitlines(), ["probe"])
                self.assertEqual(git_snapshot(self.repo), after_writer)

    def assert_process_gone(self, pid):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail("Git from the terminated read is still present")

    @contextmanager
    def hanging_git(self, repo, *, releasable=False):
        with TemporaryDirectory(dir=self.tmp) as temp:
            directory = Path(temp)
            pid_file = directory / "pid"
            blocked = directory / "block"
            blocked.touch()
            real_git = shutil.which("git")
            self.assertIsNotNone(real_git)
            script = directory / "git"
            script.write_text("""#!/bin/sh
if [ "$PWD" = "$HUB_TEST_GIT_CWD" ] && [ "${HUB_TEST_READER:-}" = yes ]; then
    printf '%s\n' probe >> "$HUB_TEST_GIT_PID.probes"
fi
if [ "$PWD" = "$HUB_TEST_GIT_CWD" ] && [ "${HUB_TEST_READER:-}" = yes ] && [ -f "$HUB_TEST_GIT_BLOCK" ]; then
    printf '%s' "$$" > "$HUB_TEST_GIT_PID.tmp"
    mv "$HUB_TEST_GIT_PID.tmp" "$HUB_TEST_GIT_PID"
    if [ "$HUB_TEST_GIT_WAIT" = yes ]; then
        while [ -f "$HUB_TEST_GIT_BLOCK" ]; do /bin/sleep 0.02; done
    else
        exec /bin/sleep 60
    fi
fi
exec "$HUB_TEST_GIT_REAL" "$@"
""", encoding="utf-8")
            script.chmod(0o700)
            with patch.dict(os.environ, {
                "PATH": str(directory) + os.pathsep + os.environ["PATH"],
                "HUB_TEST_GIT_CWD": str(repo), "HUB_TEST_GIT_REAL": real_git,
                "HUB_TEST_GIT_BLOCK": str(blocked), "HUB_TEST_GIT_PID": str(pid_file),
                "HUB_TEST_GIT_WAIT": "yes" if releasable else "no",
            }):
                try:
                    yield pid_file, blocked
                finally:
                    if pid_file.exists():
                        try:
                            os.kill(int(pid_file.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def test_wrong_git_dir_cannot_redirect_scan(self):
        self.bootstrap()
        other = self.new_repo("other")
        self.bootstrap(repo=other, lead="other")
        self.question(self.group_ids(other)[0], repo=other)
        env = dict(os.environ, GIT_DIR=str(other / ".git"))
        output = self.invoke("digest", "--input", "-", payload=json.dumps(self.input()), env=env).stdout
        self.assertIn("全部已处理，暂无待你答复", output)
        self.assertNotIn(FALLBACK, output)

    def test_open_preview_and_external_round_trip(self):
        self.bootstrap()
        log = self.tmp / "launch-events"
        log.touch()
        argv = ["python3", "-B", "-c", LAUNCH_HARNESS, str(log), str(SCRIPT)]
        before = git_snapshot(self.repo)
        try:
            opened = subprocess.run(argv + ["open", "--t3-preview", "--input", "-"],
                                    cwd=self.repo, input=json.dumps(self.input()), text=True,
                                    capture_output=True, timeout=16)
            self.assertEqual(opened.returncode, 0, "open must launch and emit a preview target")
            self.assertEqual(len(opened.stdout.splitlines()), 1)
            payload = json.loads(opened.stdout)
            target = payload["target"]
            self.assertEqual(target["kind"], "environment-port")
            self.assertEqual(target["protocol"], "http")
            self.assertTrue(target["path"].startswith("/#"))
            url = f"http://127.0.0.1:{target['port']}{target['path']}"
            self.assertEqual(Panel(url, None).state(self)["status"], "ready")
            external = subprocess.run(argv + ["open-external"], cwd=self.repo, input=opened.stdout,
                                      text=True, capture_output=True, timeout=16)
            self.assertEqual(external.returncode, 0, "open-external must accept the preview target")
            events = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual([value for name, value in events if name == "browser"], [url])
            self.assertEqual(sum(name == "server" for name, _ in events), 1)
            self.assertEqual(git_snapshot(self.repo), before)
        finally:
            for name, value in map(json.loads, log.read_text().splitlines()):
                if name == "server":
                    try:
                        os.kill(value, signal.SIGTERM)
                    except ProcessLookupError:
                        pass

    def test_open_accepts_near_limit_reserialized_unicode_inputs(self):
        log = self.tmp / "large-launch"
        argv = ["python3", "-B", "-c", LAUNCH_HARNESS, str(log), str(SCRIPT),
                "open", "--t3-preview", "--input", "-"]
        limit = 1024 * 1024
        for char in ("汉", "𠀀"):
            log.write_text("", encoding="utf-8")
            texts = [{"key": f"{i:064x}", "question": "请确认" + char * 110, "recommendation": "请确认"}
                     for i in range(200)]
            empty_roots = ["/sample/"] * 200
            base_size = len(json.dumps(self.input(empty_roots, texts)).encode())
            unit_size = len(json.dumps(char)) - 2
            per_root = (limit - base_size - 80) // (200 * unit_size)
            roots = ["/sample/" + char * per_root] * 200
            body = self.input(roots, texts)
            size = len(json.dumps(body).encode())
            self.assertLess(size, limit)
            self.assertGreater(size, limit - 2500)
            self.assertTrue(all(len(root) < 4096 for root in roots))
            with self.subTest(character=char):
                try:
                    result = subprocess.run(argv, cwd=self.repo, text=True, capture_output=True,
                                            input=json.dumps(body, ensure_ascii=False), timeout=18)
                    self.assertEqual(result.returncode, 0, "open must accept input below both size limits")
                    target = json.loads(result.stdout)["target"]
                    self.assertEqual(target["kind"], "environment-port")
                    url = f"http://127.0.0.1:{target['port']}{target['path']}"
                    self.assertEqual(Panel(url, None).request("/", token=False)[0], 200)
                finally:
                    for kind, pid in map(json.loads, log.read_text().splitlines()):
                        if kind == "server":
                            try:
                                os.kill(pid, signal.SIGTERM)
                            except ProcessLookupError:
                                pass

    def test_digest_caps_whole_progress_rows_and_counts_idle_groups(self):
        links = []
        for i in range(14):
            lead = f"progress-{i:02}"
            link = f"t3-thread://v2/sample/{lead}"
            created = groups.bootstrap(self.repo, target_ref="main", lead_thread=lead, project="sample",
                                       stream=lead, lead_link=f"[Progress]({link})", inherit_prefs=False)
            if i < 13:
                gid = created["groupId"]
                groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread=f"dispatcher-{i:02}")
                item, = [row for row in self.group(gid)["outbox"] if row["kind"] == "dispatcher.init"]
                self.assertFalse(item["acked"])
                links.append(link)
        output = self.hub("digest")
        self.assertLessEqual(len(output), 8000)
        self.assertIn("另有 1 个协调器未列出", output)
        self.assertIn("1 个空闲协调器", output)
        entries = re.findall(r"\[打开 Coordinator\]\((t3-thread://[^)]+)\)", output)
        self.assertEqual(len(set(entries)), 12)
        self.assertTrue(set(entries) <= set(links))

    def test_D4_only_proven_worktrees_have_state_opened(self):
        gid = self.bootstrap()
        self.bootstrap(lead="other-lead", dispatcher="other-dispatcher", extra=("--stream", "other"))
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        self.live_flow(gid)
        workflow = ["bash", SCRIPT.parent / "t3-workflow-state.sh"]
        meta = dict(self.launch_payload()["meta"], taskThreadId="worker", taskTitle="Private state title")
        self.run_process(workflow + ["init"], self.worktree, data=json.dumps({"taskMeta": meta}))
        state_path = Path(self.run_process(["git", "rev-parse", "--absolute-git-dir"], self.worktree).strip())
        state_path /= "t3-workflow-state.json"
        script = """
import os
import runpy
import sys

script, wanted, log = sys.argv[1:]
sys.argv = [script, "scan"]

def audit(event, args):
    if event == "open" and isinstance(args[0], str):
        if os.path.abspath(args[0]) == wanted or args[0] == os.path.basename(wanted):
            with open(log, "a", encoding="utf-8") as handle:
                print("opened", file=handle)

sys.addaudithook(audit)
runpy.run_path(script, run_name="__main__")
"""
        self.forget_launch(gid)
        log = self.tmp / "opens"
        for branch in ("feat/task", "feat/switched", "detached", "foreign-task", "external-git-directory"):
            if branch == "feat/switched":
                self.run_process(["git", "switch", "-qc", branch], self.worktree)
            elif branch == "detached":
                self.run_process(["git", "switch", "-q", "--detach"], self.worktree)
            elif branch == "foreign-task":
                self.run_process(["git", "switch", "-q", "feat/task"], self.worktree)
                self.run_process(workflow + ["patch", "--json", '{"taskMeta":{"taskThreadId":"other-worker"}}'],
                                 self.worktree)
            elif branch == "external-git-directory":
                external = self.tmp / "external-worktree-git"
                shutil.copytree(state_path.parent, external)
                (external / "commondir").write_text(str(self.repo / ".git") + "\n", encoding="utf-8")
                (self.worktree / ".git").write_text(f"gitdir: {external}\n", encoding="utf-8")
                self.assertEqual(self.run_process(["git", "rev-parse", "--absolute-git-dir"],
                                                  self.worktree).strip(), str(external))
                self.assertEqual(self.run_process(
                    ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], self.worktree
                ).strip(), str(self.repo / ".git"))
                state_path = external / state_path.name
            expected_opens = 1 if branch in ("feat/task", "foreign-task") else 0
            log.write_text("", encoding="utf-8")
            with self.subTest(branch=branch):
                result = subprocess.run(
                    ["python3", "-I", "-B", "-c", script, str(SCRIPT), str(state_path), str(log)],
                    cwd=self.repo, input=json.dumps(str(self.repo)), text=True, capture_output=True,
                    start_new_session=True, timeout=12,
                )
                self.assertEqual(result.returncode, 0, "scan must finish with usable group facts")
                self.assertEqual(log.read_text().splitlines(), ["opened"] * expected_opens)
            with self.subTest(branch=branch, surface="api"), self.server() as panel:
                rows = panel.state(self)["coordinators"]
                self.assertEqual(len(rows), 2)
                self.assertEqual(any(row["title"] == "Private state title" for row in rows),
                                 branch == "feat/task")

    def test_unsafe_directories_are_not_entered_and_other_repository_survives(self):
        gid = self.bootstrap()
        self.question(gid, "primary")
        self.live_flow(gid)
        other = self.new_repo("healthy")
        healthy = self.bootstrap(repo=other)
        self.question(healthy, "healthy", repo=other)
        area = self.group_file(gid).parent.parent
        group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        group_store.ensure_private_dir(group_store.hook_state_dir(self.repo), create=True)
        log = self.tmp / "unsafe-opens"
        harness = """
import os
import runpy
import sys

script, forbidden, alternate, log = sys.argv[1:]
sys.argv = [script, "scan"]

def audit(event, args):
    if event not in {"open", "os.listdir", "os.scandir"} or not args:
        return
    path = args[0]
    if isinstance(path, str):
        path = os.path.abspath(path)
        if any(path.startswith(root + os.sep) or (event != "open" and path == root)
               for root in (forbidden, alternate)):
            with open(log, "a", encoding="utf-8") as handle:
                print(event, file=handle)

sys.addaudithook(audit)
runpy.run_path(script, run_name="__main__")
"""
        directories = [area, area / "groups", area / "commands", area / "receipts",
                       area / "hook-state", self.repo / ".git/t3-flow-v1"]
        for directory in directories:
            for unsafe in ("mode", "symlink"):
                with self.subTest(directory=directory.name, unsafe=unsafe):
                    self.assertTrue(directory.is_dir())
                    mode = directory.stat().st_mode & 0o777
                    alternate = self.tmp / "unsafe-target"
                    if unsafe == "mode":
                        directory.chmod(0o777)
                    else:
                        directory.rename(alternate)
                        directory.symlink_to(alternate, target_is_directory=True)
                    try:
                        log.write_text("", encoding="utf-8")
                        with self.subTest(surface="audit"):
                            scan = subprocess.run(
                                ["python3", "-I", "-B", "-c", harness, str(SCRIPT),
                                 str(directory), str(alternate), str(log)], cwd=self.repo,
                                input=json.dumps(str(self.repo)), text=True, capture_output=True,
                                start_new_session=True, timeout=12,
                            )
                            self.assertEqual(scan.returncode, 0, "scan must report unsafe coverage")
                            self.assertEqual(log.read_text(), "", "refused directory was opened")
                        with self.subTest(surface="api"), self.server(self.input([self.repo, other])) as panel:
                            result = panel.state(self)
                            self.assertTrue(result["partial"])
                            self.assertEqual(len(result["notices"]), 1)
                            self.assertIn("Choose healthy", [r["original"]["question"]
                                                          for r in result["decisions"] if r["original"]])
                    finally:
                        if unsafe == "mode":
                            directory.chmod(mode)
                        else:
                            directory.unlink()
                            alternate.rename(directory)

    def test_scan_preserves_groups_after_slow_health_and_failed_alias_roots(self):
        gid = self.bootstrap()
        self.question(gid)
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        self.live_flow(gid)
        healthy = self.new_repo("healthy")
        other = self.bootstrap(repo=healthy)
        self.question(other, "independent", repo=healthy)
        alias = self.tmp / "alias"
        self.run_process(["git", "worktree", "add", "-q", "--detach", alias], self.repo)
        for case, blocked_root, roots in [
            ("health", self.worktree, [self.repo, healthy]),
            ("aliases", self.repo, [self.repo, alias, alias, healthy]),
        ]:
            with self.subTest(case=case):
                with self.hanging_git(blocked_root) as (pid_file, _), self.server(self.input(roots)) as panel:
                    view = panel.state(self)
                    self.assertTrue(pid_file.exists(), "test Git must reach the selected slow operation")
                    self.assert_process_gone(int(pid_file.read_text()))
                    self.assertTrue(view["partial"])
                    self.assertCountEqual([row["repo"] for row in view["decisions"]], ["repo", "healthy"])
                    self.assertEqual(len(view["notices"]), 1)

    def test_same_named_failed_repositories_have_independent_coverage(self):
        (self.tmp / "first").mkdir()
        (self.tmp / "second").mkdir()
        first = self.new_repo("first/same")
        second = self.new_repo("second/same")
        directories = []
        for directory in (first, second):
            gid = self.bootstrap(repo=directory)
            record_dir = self.group_file(gid, directory).parent
            record_dir.chmod(0o777)
            directories.append(directory)
        # The root labels are identical, while the two Git common directories differ.
        with self.server(self.input(directories)) as panel:
            result = panel.state(self)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(len(result["notices"]), 2)

    def test_idle_exit_reaps_server_and_its_scan(self):
        self.bootstrap()
        with self.hanging_git(self.repo, releasable=True) as (pid_file, blocked), self.server() as panel:
            with ThreadPoolExecutor(max_workers=1) as executor:
                request = executor.submit(panel.state, self)
                deadline = time.monotonic() + 4
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(pid_file.exists(), "scan must start")
                pid = int(pid_file.read_text())
                blocked.unlink()
                self.assertEqual(request.result(timeout=15)["status"], "ready")
            try:
                self.assertEqual(panel.process.wait(timeout=65), 0)
            except subprocess.TimeoutExpired:
                self.fail("server must exit after the supported 60-second idle interval")
            self.assert_process_gone(pid)

    def test_hostile_digest_titles_paths_credentials_and_environment_bound_links(self):
        lead = "sample-lead"
        target = "t3-thread://v2/sample-env/" + lead
        gid = self.bootstrap(lead=lead, extra=("--environment", "sample-env", "--lead-link", f"[Sample]({target})"))
        self.question(gid)
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        self.live_flow(gid)
        workflow = ["bash", SCRIPT.parent / "t3-workflow-state.sh"]
        meta = dict(self.launch_payload()["meta"], taskThreadId="worker")
        self.run_process(workflow + ["init"], self.worktree, data=json.dumps({"taskMeta": meta}))
        self.forget_launch(gid)
        for raw, expected in [
            ("Keep @sample ![image](https://sample.invalid/p) <tag>", "＠sample"),
            ("Read /Users/sample/项目 资料/readme.md", "（路径）"),
            ("Load github_pat_sampleCredential012", "（已隐藏）"),
            ("Load sk-sampleCredential012", "（已隐藏）"),
            ("Load xoxb-sampleCredential012", "（已隐藏）"),
            ("Load AKIA0123456789SAMPLE", "（已隐藏）"),
            ("Load key:sampleCredential012", "（已隐藏）"),
            ("Load secret=sampleCredential012", "（已隐藏）"),
            ("Load password:sampleCredential012", "（已隐藏）"),
            ("Open https://sample.invalid/private", "（链接）"),
        ]:
            self.run_process(workflow + ["patch", "--json", json.dumps({"taskMeta": {"taskTitle": raw}})],
                             self.worktree)
            self.assertEqual(json.loads(self.run_process(workflow + ["show"], self.worktree))["taskMeta"]["taskTitle"], raw)
            with self.subTest(title=raw):
                output = self.hub("digest")
                self.assertIn(expected, output)
                self.assertNotIn(raw, output)
                self.assertNotIn("https://sample.invalid", output)
                self.assertNotIn("@sample", output)
                self.assertNotIn("<tag>", output)
        for environment, link, expected in [
            ("sample-env", target, target),
            ("other-env", target, None),
            ("local", target, target),
            ("local", "t3-thread://v2/sample-env/old-lead", None),
        ]:
            with self.subTest(environment=environment, link=link):
                with self.changed(self.group_file(gid),
                                  lambda g: g.update(environment=environment, leadLink=f"[Sample]({link})")):
                    with self.server() as panel:
                        decision, = panel.state(self)["decisions"]
                        self.assertEqual(decision["link"], expected)

    def test_refused_task_sources_do_not_supply_progress_facts(self):
        gid = self.bootstrap(lead="source-lead")
        self.question(gid, "primary")
        flow = self.live_flow(gid)
        other = self.bootstrap(lead="other-lead", extra=("--stream", "second"))
        self.question(other, "healthy")
        foreign_flow = self.live_flow(other)
        primary_file = self.group_file(gid)
        launch_dir = primary_file.parent.parent / "commands"
        launch = group_store.command_file_path(self.repo, gid, "launch")
        (launch_dir / f"{gid}-x").mkdir()
        bait = launch_dir.parent / "bait.json"
        shutil.copy2(launch, bait)
        receipt = self.receipt(gid, flow, "original")
        receipt_path = Path(receipt["path"])
        foreign = self.new_repo("foreign")
        workflow = ["bash", SCRIPT.parent / "t3-workflow-state.sh"]
        meta = dict(self.launch_payload()["meta"], taskThreadId="worker", taskTitle="Foreign title")
        self.run_process(workflow + ["init"], foreign, data=json.dumps({"taskMeta": meta}))
        outside = self.tmp / "outside-plan"
        outside.write_text("Private plan contents", encoding="utf-8")
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        meta["taskTitle"] = "Proven title"
        # The state writer accepts a plan reference as metadata; the Hub never opens it.
        self.run_process(workflow + ["init"], self.worktree, data=json.dumps({"taskMeta": meta}))
        worktree_git = self.run_process(["git", "rev-parse", "--absolute-git-dir"], self.worktree).strip()
        worktree_state = Path(worktree_git) / "t3-workflow-state.json"
        foreign_state = foreign / ".git/t3-workflow-state.json"
        original = json.loads(foreign_flow.read_text())
        self.assertNotEqual(original["groupScopeId"], json.loads(flow.read_text())["groupScopeId"])

        def replace_scope(record):
            record.clear()
            record.update(original)

        cases = [
            ("launch", primary_file, lambda r: r["tasks"][TASK].update(launchCommandId="x/../../bait"),
             bait, False),
            ("scope", flow, replace_scope, None, False),
            ("foreign group", receipt_path, lambda r: r.update(groupId=other, recordedAt=ago(40)), None, False),
            ("foreign task", receipt_path, lambda r: r.update(taskId="different-task", recordedAt=ago(40)), None, False),
            ("foreign worktree", flow, lambda r: r.update(worker=str(foreign)), foreign_state, False),
            ("outside plan", worktree_state, lambda r: r["taskMeta"].update(planDocRef=str(outside)), outside, True),
        ]
        for case, path, edit, refused, expected_title in cases:
            with self.changed(path, edit):
                if refused:
                    with self.subTest(case=case, surface="audit"):
                        self.assert_no_source_open(refused)
                with self.subTest(case=case, surface="api"), self.server() as panel:
                    view = panel.state(self)
                    originals = [r["original"]["question"] for r in view["decisions"] if r["original"]]
                    self.assertIn("Choose healthy", originals)
                    row, = [r for r in view["decisions"] if (r["original"] or {}).get("question") == "Choose primary"]
                    self.assertNotEqual(row["title"], "Foreign title")
                    if case in ("foreign worktree", "outside plan", "scope"):
                        self.assertEqual(row["title"] == "Proven title", expected_title)
                    self.assertFalse(any("任务结果还没有更新到进度中" in r["problems"]
                                         for r in view["coordinators"]))
            if case == "launch":
                self.forget_launch(gid)

    def assert_no_source_open(self, refused):
        marker = self.tmp / "refused-open"
        marker.write_text("", encoding="utf-8")
        harness = """
import os
import runpy
import sys

script, refused, marker = sys.argv[1:]
sys.argv = [script, "scan"]

def audit(event, args):
    if event == "open" and isinstance(args[0], str) and os.path.abspath(args[0]) == refused:
        with open(marker, "a", encoding="utf-8") as handle:
            print("opened", file=handle)

sys.addaudithook(audit)
runpy.run_path(script, run_name="__main__")
"""
        result = subprocess.run(
            ["python3", "-I", "-B", "-c", harness, str(SCRIPT), str(refused), str(marker)],
            cwd=self.repo, input=json.dumps(str(self.repo)), text=True, capture_output=True,
            start_new_session=True, timeout=12,
        )
        self.assertEqual(result.returncode, 0, "scan must continue after identifying the refused source")
        self.assertEqual(marker.read_text(), "", "the refused source must not be opened")

    def test_scan_audit_rejects_transient_writes_and_flow_locks(self):
        gid = self.bootstrap()
        self.question(gid)
        self.launch_v2_record(gid)
        blocked = self.tmp / "audit-violations"
        harness = """
import json
import os
import runpy
import sys

log, script, root = sys.argv[1:]
sys.argv = [script, "scan"]
sys.path.insert(0, os.path.dirname(os.path.dirname(script)))
from communication import store

def fail(event, path):
    with open(log, "a", encoding="utf-8") as handle:
        print(json.dumps([event, str(path)]), file=handle)
    raise AssertionError("Hub scan attempted a write or lock")

def audit(event, args):
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        paths = args[:1]
    elif event in {"os.remove", "os.mkdir", "os.rmdir", "os.chmod"}:
        paths = args[:1]
    elif event == "os.rename":
        paths = args[:2]
    else:
        return
    for path in paths:
        if isinstance(path, (str, bytes)) and os.path.commonpath(
                [root, os.path.abspath(os.fsdecode(path))]) == root:
            fail(event, path)

def reject_transaction(*args, **kwargs):
    fail("store.transaction", root)

store.transaction = reject_transaction
sys.addaudithook(audit)
runpy.run_path(script, run_name="__main__")
"""
        before = git_snapshot(self.repo)
        process = subprocess.run(["python3", "-I", "-B", "-c", harness, str(blocked), str(SCRIPT), str(self.repo)],
                                 cwd=self.repo, input=json.dumps(str(self.repo)), text=True,
                                 capture_output=True, start_new_session=True, timeout=12)
        self.assertFalse(blocked.exists(), "scan must not attempt a transient write or flow transaction")
        self.assertEqual(git_snapshot(self.repo), before)
        self.assertEqual(process.returncode, 0, "scan must emit the healthy group without writing")
        self.assertIn("group", process.stdout, "scan must report the healthy group")

    def group_ids(self, repo):
        return [json.loads(path.read_text())["groupId"]
                for path in (repo / ".git/t3-project-groups-v1/groups").glob("*.json")]


if __name__ == "__main__":
    unittest.main()
