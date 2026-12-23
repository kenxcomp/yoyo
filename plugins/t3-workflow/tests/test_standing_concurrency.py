"""Order real CLI processes at the documented lock boundaries."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from standing_group_support import CATEGORY, INCIDENT, ROOT, TASK, GroupFixture, group_store

OBSERVE_LOCK = """
import fcntl, os, runpy, sys
lock, script, *args = sys.argv[1:]
inode = os.stat(lock).st_ino
flock = fcntl.flock
def observe(handle, operation):
    fd = handle if isinstance(handle, int) else handle.fileno()
    try:
        return flock(handle, operation)
    except BlockingIOError:
        if os.fstat(fd).st_ino == inode:
            print("expected lock busy", file=sys.stderr, flush=True)
        raise
fcntl.flock = observe
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""

BEFORE_REPLACE = """
import os, runpy, sys
target, script, *args = sys.argv[1:]
replace = os.replace
def barrier(src, dst, **kwargs):
    if os.fspath(dst) == target:
        print("commit pending", file=sys.stderr, flush=True)
        if sys.stdin.readline() != "commit\\n":
            os._exit(89)
    return replace(src, dst, **kwargs)
os.replace = barrier
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


class StandingConcurrency(GroupFixture):
    @contextmanager
    def child(self, command, *, cwd=None):
        with subprocess.Popen(command, cwd=cwd or self.repo, env=self.env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                yield process
            finally:
                if process.poll() is None:
                    process.kill()

    def finish(self, process):
        out, err = process.communicate(timeout=12)
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)

    def wait_locked(self, path, process, description):
        # A CR command starts slowly on a loaded machine; only a failure waits this long.
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                result = self.finish(process)
                self.fail(f"{description} exited before acquiring the lock: {result.stdout}{result.stderr}")
            try:
                fd = os.open(path, os.O_RDONLY)
            except FileNotFoundError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return
            finally:
                os.close(fd)
        self.fail(f"{description} did not acquire its earlier lock")

    def signal(self, process, expected):
        ready, _, _ = select.select([process.stderr], [], [], 4)
        self.assertTrue(ready, f"process did not reach barrier: {expected}")
        self.assertEqual(process.stderr.readline().strip(), expected)

    @property
    def rules_lock(self):
        return self.base / "standing" / "rules.lock"

    @property
    def group_lock(self):
        return group_store.group_path(self.repo, "refs/heads/main").with_suffix(".lock")

    def race_result(self, *, stage, crash=False, reconcile=False):
        self.rules(CATEGORY)
        dossier = self.dossier(self.pause(reconcile=reconcile))
        if stage == "permit":
            self.admit(dossier)
            operation = self.group_argv("permit", *self.command_args())
        else:
            operation = self.group_argv(*self.submit_args(dossier))
        changed = dict(INCIDENT, decisionEffects=["separate-task"])
        worker = [sys.executable, "-B", "-c", OBSERVE_LOCK, self.task_lock(),
                  ROOT / "scripts/t3-flow.py", *self.result_args(changed, "contradiction")]
        group_file = group_store.group_path(self.repo, "refs/heads/main")
        paused = [sys.executable, "-B", "-c", BEFORE_REPLACE, group_file, *operation[2:]]
        with ExitStack() as processes:
            with self.hold(self.rules_lock) as release:
                holder = processes.enter_context(self.child(paused))
                self.wait_locked(self.task_lock(), holder, "standing authorization before rules lookup")
                publisher = processes.enter_context(self.child(worker, cwd=self.worker))
                self.signal(publisher, "expected lock busy")
                release()
                self.signal(holder, "commit pending")
                self.assertIsNone(publisher.poll())
                if crash:
                    holder.kill()
                    self.finish(holder)
                else:
                    holder.stdin.write("commit\n")
                    holder.stdin.flush()
                    self.success(self.finish(holder), f"commit standing {stage}")
                    self.assertIn("resolution", self.record()["commands"])
                self.success(self.finish(publisher), "publish contradictory worker receipt")
        if stage == "submit" and crash:
            before = self.files()
            self.assertNotEqual(self.submit(dossier).returncode, 0)
            self.assertEqual(self.files(), before)
        elif stage == "permit" and crash:
            self.rejected_permit(self.permit(), self.receipts())
        elif stage == "submit":
            self.obj(self.group("claim", *self.command_args()), "claim already admitted command")
            self.rejected_permit(self.permit(), {})
        else:
            with self.hold(self.task_lock()):
                self.assertTrue(self.permitted(self.permit())["idempotent"])

    def test_SR_I_2_D6_submit_before_result_then_permit_refuses(self):
        self.race_result(stage="submit")

    def test_SR_I_2_D6_permit_before_result_and_recovers_with_task_locked(self):
        self.race_result(stage="permit")

    def test_SR_I_2_D6_submit_crash_releases_task_for_result(self):
        self.race_result(stage="submit", crash=True, reconcile=True)

    def test_SR_I_2_D6_permit_crash_releases_task_for_result(self):
        self.race_result(stage="permit", crash=True, reconcile=True)

    def test_SR_I_2_D6_result_before_submit_with_control(self):
        self.rules(CATEGORY)
        decision = self.pause()
        dossier = self.dossier(decision)
        _, incompatible = self.publish(dict(INCIDENT, decisionEffects=["separate-task"]), "conflict")
        before = self.files()
        self.assertNotEqual(self.submit(dossier).returncode, 0)
        self.assertEqual(self.files(), before)
        path = group_store.receipts_dir(self.repo) / (incompatible["receiptId"] + ".json")
        path.unlink()
        self.publish(INCIDENT, "conflict")
        self.admit(dossier)
        self.permitted(self.permit())

    def test_SR_I_5_D17_revoke_before_permit(self):
        rules = self.rules(CATEGORY)
        decision = self.seed_pause()
        self.admit(self.dossier(decision))
        _, slot = group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")
        with ExitStack() as processes:
            with self.hold(slot) as release:
                operation = self.group_argv("permit", *self.command_args())
                observed = [sys.executable, "-B", "-c", OBSERVE_LOCK, slot, *operation[2:]]
                authorizer = processes.enter_context(self.child(observed))
                self.signal(authorizer, "expected lock busy")
                self.obj(self.standing(*self.revoke_args(rules)), "revoke before permit can check rule")
                self.assertIsNone(authorizer.poll())
                # Release the slot before collecting the result.
                release()
                self.rejected_permit(self.finish(authorizer), {})
        self.rules(CATEGORY)
        self.admit(self.dossier(decision, cid="control"), "control")
        self.assertTrue(self.obj(self.permit("control"), "reenabled rule authorizes same action")["permitted"])

    def test_SR_I_5_D17_permit_before_revoke_and_recovery_while_locked(self):
        rules = self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        target = group_store.group_path(self.repo, "refs/heads/main")
        permit = [sys.executable, "-B", "-c", BEFORE_REPLACE, target,
                  *self.group_argv("permit", *self.command_args())[2:]]
        revoke = [sys.executable, "-B", "-c", OBSERVE_LOCK, self.rules_lock,
                  ROOT / "scripts/t3-standing.py", *self.revoke_args(rules)]
        with self.child(permit) as holder:
            self.signal(holder, "commit pending")
            self.wait_locked(self.rules_lock, holder, "permit before group commit")
            with self.child(revoke) as revoker:
                self.signal(revoker, "expected lock busy")
                self.assertIsNone(revoker.poll())
                holder.stdin.write("commit\n")
                holder.stdin.flush()
                initial = self.permitted(self.finish(holder))
                self.obj(self.finish(revoker), "revocation after permit")
        with self.hold(self.rules_lock):
            retry = self.permitted(self.permit())
        self.assertTrue(retry["idempotent"])
        self.assertEqual(retry["auditId"], initial["auditId"])

    def record_args(self, dossier=None, *, key="race"):
        if dossier is None:
            dossier = self.describe(CATEGORY, {"kind": "choice", "outcome": "Use SQLite"})
        return ["bash", ROOT / "scripts/t3-autonomous-state.sh", "record-standing-decision",
                "--json", json.dumps(dossier), "--dedupe-key", key]

    def enable_args(self):
        return ["bash", ROOT / "scripts/t3-autonomous-state.sh", "enable",
                "--coordinator", "other-slot", "--target-branch", "main"]

    def enable_race(self, *, authorize_first, outside=False, repair=False, cr=False):
        cwd = self.repo
        project_lock = self.repo / ".git"
        if outside:
            cwd = self.tmp / "standalone"
            cwd.mkdir()
            project_lock = cwd
            self.project_key = self.values(self.auto("path", cwd=cwd))["PROJECT_KEY"]
        authorization = self.cr_ruling() if cr else self.record_args()
        if not cr:
            self.rules(CATEGORY)
        slot = Path(self.values(self.auto("path", "--coordinator", "other-slot", cwd=cwd))["LOCK_FILE"])
        lock = self.rules_lock if authorize_first else slot
        first = authorization if authorize_first else self.enable_args()
        second = self.enable_args() if authorize_first else authorization
        with ExitStack() as processes:
            with self.hold(lock) as release:
                if repair:
                    relocated = self.tmp / "backing-state"
                    self.base.rename(relocated)
                    self.base.symlink_to(relocated, target_is_directory=True)
                try:
                    winner = processes.enter_context(self.child(first, cwd=cwd))
                    self.wait_locked(project_lock, winner, "first operation in enable race")
                finally:
                    if repair:
                        self.base.unlink()
                        relocated.rename(self.base)
                with self.child(second, cwd=cwd) as contender:
                    self.assertIsNone(contender.poll())
                    if authorize_first:
                        self.assertFalse(slot.with_suffix(".json").exists())
                    else:
                        self.assertEqual(self.receipts(), {})
                    release()
                    self.success(self.finish(winner), "first operation completes")
                    result = self.finish(contender)
        if authorize_first:
            self.success(result, "enable follows authorization")
            self.assertEqual(len(self.receipts()), 1)
        else:
            self.assertEqual(result.returncode, 1)
            if not cr:
                self.assertIn("ALLOWED=0", result.stdout.splitlines())
            self.assertEqual(self.receipts(), {})
            state = json.loads(slot.with_suffix(".json").read_bytes())
            self.success(self.auto("disable", "--coordinator", "other-slot", "--session", state["sessionId"],
                                   "--schedule-cleanup-status", "none", cwd=cwd), "disable winning session")
            self.success(self.run_cli(authorization, cwd=cwd), "same authorization after disabling the session")
            self.assertEqual(len(self.receipts()), 1)

    def test_SR_I_6_D1_authorization_before_enable_in_git(self):
        self.enable_race(authorize_first=True)

    def test_SR_I_6_D1_enable_before_authorization_in_git(self):
        self.enable_race(authorize_first=False)

    def test_SR_I_6_D1_authorization_before_enable_outside_git(self):
        self.enable_race(authorize_first=True, outside=True)

    def test_SR_I_6_D1_enable_before_authorization_outside_git(self):
        self.enable_race(authorize_first=False, outside=True)

    def test_SR_I_6_D1_project_enable_timeout_leaves_no_session(self):
        self.rules(CATEGORY)
        slot = Path(self.values(self.auto("path", "--coordinator", "other-slot"))["STATE_FILE"])
        with self.hold(self.repo / ".git"):
            refused = self.run_cli(self.enable_args())
            self.assertNotEqual(refused.returncode, 0)
            self.assertFalse(slot.exists())
            self.assertEqual(self.receipts(), {})
        self.success(self.run_cli(self.enable_args()), "enable after project lock is released")
        self.assertTrue(slot.exists())

    def test_SR_I_5_rules_lock_timeout_refuses_without_permit(self):
        self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        with self.hold(self.rules_lock):
            self.rejected_permit(self.permit(), {})
            self.assertEqual(self.entry()["status"], "claimed")
        self.permitted(self.permit())

    def ungrouped_subject(self):
        # Prepare a real workflow outside the fixture's active group.
        from test_flow import FlowFixture
        flow = FlowFixture()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        os.environ.update(T3_AUTONOMOUS_STATE_DIR=str(self.base), T3_FLOW_AUTO_DELIVER="0")
        flow.meta["implementationAuthorized"] = False
        flow.first()
        (flow.worker / "plan.md").write_text("# Standalone workflow plan\n")
        self.env.update(T3_AUTONOMOUS_STATE_DIR=str(self.base))
        result = self.run_cli(["bash", ROOT / "scripts/t3-workflow-state.sh", "patch", "--file",
                               self._wjson("standalone-plan", {"taskMeta": {"planDocRef": "plan.md"}})],
                              cwd=flow.worker)
        self.success(result, "register standalone plan")
        return flow

    def test_SR_I_6_D9_group_creation_cannot_overtake_advance(self):
        fixture = self.ungrouped_subject()
        self.repo = fixture.repo
        self.project_key = self.values(self.auto("path"))["PROJECT_KEY"]
        self.rules("planning-only-approval")
        action = self.obj(self.standing("advance-subject", "--transition", "plan-approval",
                                        "--worktree", fixture.worker), "compute standalone plan subject")
        dossier = self.describe("planning-only-approval", action)
        group_lock = group_store.groups_root(self.repo) / "groups.lock"
        bootstrap = self.group_argv("bootstrap", "--target", "main", "--lead", "lead",
                                    "--project", "example", "--no-send")
        with ExitStack() as processes:
            with self.hold(self.rules_lock) as release:
                authorizer = processes.enter_context(self.child(self.record_args(dossier)))
                self.wait_locked(group_lock, authorizer, "advance holds repository groups lock")
                with self.child(bootstrap) as creator:
                    self.assertIsNone(creator.poll())
                    self.assertEqual(self.receipts(), {})
                    release()
                    self.success(self.finish(authorizer), "advance precedes creation")
                    self.success(self.finish(creator), "group creation follows authorization")
        before = self.receipts()
        refused = self.run_cli(self.record_args(dossier, key="after-create"))
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(self.receipts(), before)

    def other_target_subject(self):
        fixture = self.ungrouped_subject()
        self.repo = fixture.repo
        self.project_key = self.values(self.auto("path"))["PROJECT_KEY"]
        self.rules("planning-only-approval")
        self.success(self.run_cli(["git", "branch", "other"]), "create second target")
        group = self.obj(self.group("bootstrap", "--target", "other", "--lead", "other-lead",
                                    "--project", "example", "--no-send"), "open group for another target")
        self.gid = group["groupId"]
        self.obj(self.group("bind-dispatcher", "--group", self.gid, "--dispatcher", self.dispatcher,
                            "--no-send"), "bind other target Dispatcher")
        action = self.obj(self.standing("advance-subject", "--transition", "plan-approval",
                                        "--worktree", fixture.worker), "compute main target plan subject")
        return fixture, action

    def test_SR_I_6_D9_other_target_coordinator_and_dispatcher_refuse(self):
        _, action = self.other_target_subject()
        for thread in ("other-lead", self.dispatcher):
            with self.subTest(thread=thread):
                dossier = self.describe("planning-only-approval", action, thread=thread)
                before = self.files()
                result = self.run_cli(self.record_args(dossier, key=thread))
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.files(), before)
        control = self.describe("planning-only-approval", action, thread="independent")
        self.success(self.run_cli(self.record_args(control)), "unbound caller may approve main plan")

    def remote_binding_args(self, fixture, *, use_worktree, thread):
        command = dict(self.command("remote-launch", op="task.launch", taskId="remote",
                                    transportMode="remote-legacy", authSource="user-confirmed"),
                       targetRef="refs/heads/other")
        self.obj(self.group("submit", "--file", self._wjson("remote-launch", command), "--no-send"),
                 "queue remote task in another target")
        binding = self.group_argv("remote-state", "--group", self.gid, "--task", "remote",
                                  "--dispatcher", self.dispatcher, "--epoch", "1", "--environment", "remote",
                                  "--remote-thread", "other-worker" if use_worktree else thread)
        if use_worktree:
            binding.extend(["--worktree", str(fixture.worker)])
        return binding, "remote"

    def assert_binding_race(self, *, use_worktree, local):
        fixture, action = self.other_target_subject()
        thread = "planned-caller"
        dossier = self.describe("planning-only-approval", action, thread=thread)
        binding, task = (self.local_binding_args if local else self.remote_binding_args)(
            fixture, use_worktree=use_worktree, thread=thread)
        lock = group_store.group_path(self.repo, "refs/heads/other").with_suffix(".lock")
        with ExitStack() as processes:
            with self.hold(self.rules_lock) as release:
                authorizer = processes.enter_context(self.child(self.record_args(dossier)))
                self.wait_locked(lock, authorizer, "advance holds other target group lock")
                observed = [sys.executable, "-B", "-c", OBSERVE_LOCK, lock, *binding[2:]]
                binding_process = processes.enter_context(self.child(observed))
                self.signal(binding_process, "expected lock busy")
                self.assertIsNone(binding_process.poll())
                self.assertNotIn("workerThreadId", self.record()["tasks"][task])
                self.assertEqual(self.receipts(), {})
                release()
                self.success(self.finish(authorizer), "advance completes before binding")
                self.success(self.finish(binding_process), "remote binding follows advance")
        before = self.receipts()
        result = self.run_cli(self.record_args(dossier, key="after-binding"))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.receipts(), before)

    def test_SR_I_6_D9_remote_thread_binding_follows_advance(self):
        self.assert_binding_race(use_worktree=False, local=False)

    def test_SR_I_6_D9_remote_worktree_binding_follows_advance(self):
        self.assert_binding_race(use_worktree=True, local=False)

    def test_SR_I_6_D1_enable_before_authorization_when_base_repaired(self):
        self.enable_race(authorize_first=False, repair=True)

    def cr_ruling(self):
        cr = ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"
        command = ["bash", cr]
        owner = "fixture-owner"
        self.success(self.run_cli(["git", "switch", "-c", "review-rules"]), "create CR fixture branch")
        source = self.repo / "README.md"
        source.write_text("Test input\n")
        self.success(self.run_cli(["git", "-c", "commit.gpgsign=false", "commit", "-am", "Update test input"]),
                     "commit CR fixture diff")
        prepared = self.values(self.run_cli([*command, "prepare", "--purpose", "initial-full", "--mode",
                                             "full", "--base", "main", "--slots", "s1", "--owner", owner]))
        rd = prepared["ROUND_DIR"]
        self.success(self.run_cli([*command, "claim-slot", rd, "--slot", "s1", "--attempt", "1",
                                   "--owner", owner, "--provider", "codex", "--model", "fixture",
                                   "--options-json", "{}"]), "claim CR slot")
        self.success(self.run_cli([*command, "record-dispatch", rd, "--slot", "s1", "--attempt", "1",
                                   "--owner", owner, "--task-id", "review-job", "--child-thread-id",
                                   "review-worker"]), "record CR dispatch")
        findings = {"summary": "One optional improvement", "verdict": "findings", "step_back": [],
                    "out_of_scope": [], "findings": [{
                        "severity": "P2", "reopens": "", "title": "Small edge case",
                        "location": "README.md:1", "pattern": "Inconsistent example",
                        "still_wrong": "", "instances": ["README.md:1"],
                        "fix": "Adjust the example", "prevent": "Review documentation",
                    }]}
        self.success(self.run_cli([*command, "record-result", rd, "--slot", "s1", "--attempt", "1",
                                   "--owner", owner, "--task-id", "review-job",
                                   "--input", self._wjson("review-findings", findings)]), "record P2 review")
        outcome = self.values(self.run_cli([*command, "finish", rd]))
        self.assertEqual(outcome.get("RISK_ACCEPTABLE"), "1", "CR fixture exposes an acceptable P2")
        fingerprint = outcome["RISK_FP"]
        category = "cr-4r-known-risk"
        self.rules(category)
        action = {"kind": "cr.command", "command": "accept-risk", "fingerprint": fingerprint,
                  "classes": "all", "reason": "The example is optional."}
        return [*command, "accept-risk", "--standing-decision", self._wjson("ruling", self.describe(category, action)),
                fingerprint, "--base", "main"]

    def test_SR_I_6_D1_cr_authorization_before_enable(self):
        self.enable_race(authorize_first=True, cr=True)

    def test_SR_I_6_D1_enable_before_cr_authorization_when_base_repaired(self):
        self.enable_race(authorize_first=False, repair=True, cr=True)

    def test_SR_I_5_D17_permit_starts_no_subprocess_with_rules_locked(self):
        self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        wrapper = """
import fcntl, os, runpy, subprocess, sys
lock, script, *args = sys.argv[1:]
start = subprocess.Popen
def checked(*args, **kwargs):
    if os.path.exists(lock):
        with open(lock, "rb") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os._exit(85)
    return start(*args, **kwargs)
subprocess.Popen = checked
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""
        result = self.run_cli([sys.executable, "-B", "-c", wrapper, self.rules_lock,
                               *self.group_argv("permit", *self.command_args())[2:]])
        self.permitted(result)

    def test_SR_I_6_D9_flow_thread_binding_follows_advance(self):
        self.assert_binding_race(use_worktree=False, local=True)

    def test_SR_I_6_D9_flow_worktree_binding_follows_advance(self):
        self.assert_binding_race(use_worktree=True, local=True)
