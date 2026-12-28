"""Isolated Project Group fixtures for the standing-rule CLI suites."""
import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from home_isolation import isolate_home
from test_reconcile import ReconcileSuiteTest, ROOT
from communication import group_store, groups, store
from communication.contracts import digest

BASELINE = "cede359d4ebe88acd250165ff18cd40cc242668e"
TASK = "task-1"
CATEGORY = "product-fork"
RULE = {
    "ruleId": "SR-0123456789abcdef", "revision": 1,
    "createdAt": "2026-01-02T03:04:05Z", "updatedAt": "2026-01-02T03:04:05Z",
    "origin": {"via": "panel", "sessionId": "auto-example"},
}
INCIDENT = {
    "event": "decision.required", "summary": "Choose storage",
    "options": ["SQLite", "Files"], "recommendation": "SQLite",
    "decisionCategory": CATEGORY, "decisionEffects": [], "optionActions": ["other", "other"],
}


class GroupFixture(unittest.TestCase):
    _flow = ReconcileSuiteTest._flow
    _batch = ReconcileSuiteTest._batch
    _wjson = ReconcileSuiteTest._wjson
    _launch_task = ReconcileSuiteTest._launch_task
    _parse_delivery_stderr = ReconcileSuiteTest._parse_delivery_stderr

    def setUp(self):
        isolate_home(self)
        state = tempfile.TemporaryDirectory(prefix="standing-state-")
        self.addCleanup(state.cleanup)
        self.base = Path(state.name).resolve()
        env = {key: value for key, value in os.environ.items() if not key.startswith(("T3_", "GIT_"))}
        env.update(T3_AUTONOMOUS_STATE_DIR=str(self.base), PYTHONDONTWRITEBYTECODE="1",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        ReconcileSuiteTest.setUp(self)
        self.addCleanup(ReconcileSuiteTest.tearDown, self)
        # The nested setUp isolates again, which also drops the state directory chosen above.
        self.env["T3_AUTONOMOUS_STATE_DIR"] = str(self.base)
        os.environ.update(HOME=str(self.home), T3_AUTONOMOUS_STATE_DIR=str(self.base))
        self.project_key = self.values(self.auto("path"))["PROJECT_KEY"]
        self.dispatcher, self.epoch = "D1", 1

    def run_cli(self, argv, *, cwd=None, env=None):
        return subprocess.run(argv, cwd=cwd or self.repo, env=env or self.env,
                              text=True, capture_output=True, timeout=15)

    def success(self, result, what):
        self.assertEqual(result.returncode, 0, f"{what}: {result.stdout}{result.stderr}")
        return result

    def obj(self, result, what):
        return json.loads(self.success(result, what).stdout)

    def values(self, result):
        return dict(line.split("=", 1) for line in self.success(result, "shell command").stdout.splitlines()
                    if "=" in line)

    def auto(self, *args, **kwargs):
        return self.run_cli(["bash", ROOT / "scripts/t3-autonomous-state.sh", *args], **kwargs)

    def standing(self, *args):
        return self.run_cli([sys.executable, "-B", ROOT / "scripts/t3-standing.py", *args])

    def group_argv(self, *args, root=ROOT):
        return [sys.executable, "-B", root / "scripts/t3-flow.py", "group", *args]

    def group(self, *args, root=ROOT, env=None):
        return self.run_cli(self.group_argv(*args, root=root), env=env)

    def command_args(self, cid="resolution"):
        return ("--group", self.gid, "--dispatcher", self.dispatcher,
                "--epoch", str(self.epoch), "--command", cid)

    def record(self):
        return groups.find_group(self.repo, group_id=self.gid, strict=True)

    def entry(self, cid="resolution"):
        return self.record()["commands"][cid]

    def rules(self, *categories):
        folder = self.base / "standing"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / "rules.json"
        path.write_text(json.dumps({"schemaVersion": 1, "global": {},
                                   "projects": {self.project_key: dict.fromkeys(categories, RULE)}}))
        path.chmod(0o600)
        return path

    def revoke_args(self, path, category=CATEGORY):
        return ("rules", "revoke", "--scope", "project", "--category", category,
                "--digest", hashlib.sha256(path.read_bytes()).hexdigest())

    def result_args(self, incident, key=None):
        args = ["result", "--request", self.request, "--thread", "W1",
                "--incident", self._wjson("incident-" + (key or "normal"), incident)]
        if key:
            args += ["--human-direct", "--op-key", key]
        return args

    def publish(self, incident, key=None):
        result = self._flow(self.worker, *self.result_args(incident, key), ok=False)
        event = self.obj(result, "worker publishes decision.required")
        return event, self._parse_delivery_stderr(result.stderr)

    def consume_notify(self, event, meta, incident):
        self.success(self._flow(
            self.repo, "consume", "--coordinator", self.scope, "--task", TASK,
            "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
            "--result", self._wjson("event", event), "--status", "completed", "--idle",
            "--group", self.gid, "--dispatcher-thread", self.dispatcher, "--epoch", str(self.epoch),
            ok=False), "Dispatcher consumes result")
        with store.transaction(self.repo, self.scope, TASK, write=False) as rec:
            kind = rec["pauseKind"]
        notice = {
            "version": 1, "groupId": self.gid, "notificationId": "pause", "kind": "decision.required",
            "terminal": False, "epoch": self.epoch, "taskId": TASK, "decisionId": "worker-decision",
            "originKind": "worker-pause", "originReceiptId": meta["receiptId"], "pauseKind": kind,
            **{k: incident[k] for k in ("summary", "options", "recommendation")},
        }
        self.obj(self.group("notify", "--file", self._wjson("notice", notice), "--dispatcher",
                            self.dispatcher, "--no-send"), "Dispatcher opens decision with notify")

    def reconcile_args(self, meta):
        observation = {"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                       "currentRecordRunOrdinal": 1, "triggerSource": "user",
                       "assistantMessages": [meta["reportAttestation"]]}
        return ("reconcile", "--group", self.gid, "--task", TASK, "--dispatcher",
                self.dispatcher, "--epoch", str(self.epoch), "--receipt-id", meta["receiptId"],
                "--run-observation", self._wjson("run", observation), "--no-send", "--json")

    def reconcile(self, meta):
        return self.obj(self.group(*self.reconcile_args(meta)), "Dispatcher reconciles receipt")

    def launch(self, *, plan=False):
        self.request, _ = self._launch_task(authorized=not plan)
        if plan:
            (self.worker / "plan.md").write_text("# Data storage plan\n")
            self.success(self.run_cli(["bash", ROOT / "scripts/t3-workflow-state.sh", "patch", "--file",
                                       self._wjson("plan-ref", {"taskMeta": {"planDocRef": "plan.md"}})],
                                      cwd=self.worker), "register plan")

    def pause(self, *, reconcile=False, incident=INCIDENT, plan=False):
        self.launch(plan=plan)
        event, meta = self.publish(incident, "initial" if reconcile else None)
        if reconcile:
            self.reconcile(meta)
        else:
            self.consume_notify(event, meta, incident)
        decisions = [d for d in self.record()["decisions"].values() if d.get("status") == "open"]
        self.assertEqual(len(decisions), 1, "fixture opens one decision")
        return decisions[0]

    def dispatch_resolution(self, choice, cid="resolution"):
        """Prepare the run that carries a claimed choice. Without it `group complete` refuses (wip-cap.md)."""
        selection = self._batch(TASK, "resolution-batch")["modelSelection"]
        text = self.home / "resolution.txt"
        text.write_text(choice)
        prepared = self.obj(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", TASK, "--project", "proj-1", "--stage", "1",
            "--group", self.gid, "--dispatcher-thread", self.dispatcher, "--epoch", str(self.epoch), "--command-id", cid,
            "--batch", "resolution-batch", "--selection", self._wjson("resolution-selection", selection),
            "--resolution", text, ok=False), "prepare the run of the choice")
        self.assertIn("clientRequestId", prepared)

    def seed_pause(self, *, plan=False):
        """Set up the documented receipt format independently of result's new flags."""
        incident = dict(INCIDENT)
        if plan:
            incident.update(decisionKind="plan-approval", decisionCategory="planning-only-approval",
                            optionActions=["approve-plan", "other"])
        facts = {key: incident.pop(key) for key in ("decisionCategory", "decisionEffects", "optionActions")}
        decision = self.pause(incident=incident, plan=plan)
        path = group_store.receipts_dir(self.repo) / (decision["originReceiptId"] + ".json")
        original = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(original, standingFacts=facts)))
        return decision

    def command(self, cid="resolution", **fields):
        return {"version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": cid, "authSource": "standing-rule", "evidenceRef": "worker-pause", **fields}

    def dossier(self, decision, *, category=CATEGORY, cid="resolution", plan=False):
        fields = {"op": "plan.approve" if plan else "task.resolve", "taskId": TASK,
                  "decisionId": decision["decisionId"], "expectedHeadSha": self.base_sha}
        if not plan:
            fields["choice"] = decision["recommendation"]
        action = {"kind": "group.command", "command": self.command(cid, **fields), "payload": None}
        return self.describe(category, action, options=decision["options"],
                             recommended=decision["recommendation"])

    @staticmethod
    def describe(category, action, *, options=("Proceed", "Pause"), recommended="Proceed", thread="W1"):
        return {"schemaVersion": 1, "category": category, "threadId": thread, "threadLink": "",
                "summary": "Review the recommendation",
                "availableOptions": [{"label": label, "action": action if label == recommended else
                                      {"kind": "choice", "outcome": "Wait for review"}} for label in options],
                "recommendedChoice": recommended, "rationale": "The worker has reviewed the options",
                "evidence": {"plan": "Storage options"}, "effects": []}

    def submit_args(self, dossier):
        return ("submit", "--decision", self._wjson("dossier", dossier), "--no-send")

    def submit(self, dossier, *extra):
        return self.group(*self.submit_args(dossier), *extra)

    def admit(self, dossier, cid="resolution"):
        entry = self.obj(self.submit(dossier), "submit eligible standing action")["command"]
        self.assertEqual((entry["authSource"], entry["authBasis"]), ("autonomous-policy", "standing-rule"))
        self.obj(self.group("claim", *self.command_args(cid)), "claim standing action")

    def permit(self, cid="resolution", *, env=None):
        return self.group("permit", *self.command_args(cid), env=env)

    def permitted(self, result):
        grant = self.obj(result, "permit eligible standing action")
        self.assertTrue(grant["permitted"])
        self.assertEqual(grant["status"], "permit_committed")
        self.assertIsNone(self.entry().get("permitCommittedAt"))
        self.assertIsNone(self.entry().get("permitEpoch"))
        self.assertEqual(self.entry()["standingPermit"]["auditId"], grant["auditId"])
        return grant

    def receipts(self):
        return {p.relative_to(self.base): p.read_bytes() for p in self.base.glob("*/standing-audit/*.json")}

    def files(self):
        return {(root.name, p.relative_to(root)): p.read_bytes() for root in (self.base, self.repo / ".git")
                for p in root.rglob("*") if p.is_file() and not p.name.endswith(".lock")}

    def rejected_permit(self, result, before, cid="resolution"):
        if result.returncode == 0:
            self.assertFalse(json.loads(result.stdout)["permitted"])
        self.assertEqual(self.receipts(), before)
        self.assertFalse(self.entry(cid).get("standingPermit"))
        self.assertFalse(self.entry(cid).get("permitCommittedAt"))

    def task_lock(self):
        return self.repo / ".git" / "t3-flow-v1" / (digest([self.scope, TASK]) + ".lock")

    @contextmanager
    def hold(self, path):
        if not path.exists():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.touch(mode=0o600)
        fd = os.open(path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield lambda: fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def local_binding_args(self, fixture, *, use_worktree, thread):
        worker = fixture.worker if use_worktree else fixture.home / "other-worker"
        if not use_worktree:
            self.success(self.run_cli(["git", "worktree", "add", "-b", "feat/other", worker, "other"]),
                         "create other target worker")
        self.scope = self.record()["groupScopeId"]
        task = "local-task"
        batch = self._batch(task, "local-batch")
        launch = {
            "goal": "Review storage", "dirty": "clean worktree",
            "branch": "feat/x" if use_worktree else "feat/other",
            "workspace": {"type": "existing_worktree", "worktreePath": str(worker)},
            "meta": {
                "taskTitle": "Other target task", "baseRef": "other", "targetBranch": "other",
                "expectedBaseSha": fixture.sha, "completionEvidence": ["unit tests"],
                "workflowTier": "single-track", "tddExemptReason": "focused module",
                "publishAuthorized": False, "implementationAuthorized": False, "hasTrellis": False,
                "coordinatorThreadId": self.dispatcher, "modelConfig": batch["modelConfig"],
            },
        }
        cmd = dict(self.command("local-launch", op="task.launch", taskId=task,
                                authSource="user-confirmed", transportMode="local-v2"),
                   targetRef="refs/heads/other")
        launch_file = self._wjson("local-launch", launch)
        self.obj(self.group("submit", "--file", self._wjson("local-command", cmd),
                            "--payload", launch_file, "--no-send"), "queue local task")
        self.obj(self.group("claim", *self.command_args("local-launch")), "claim local task")
        flags = ["--coordinator", self.scope, "--task", task, "--project", "example",
                 "--group", self.gid, "--dispatcher-thread", self.dispatcher, "--epoch", "1"]
        prep = self.obj(self._flow(self.repo, "prepare", *flags, "--stage", "1", "--tier", "ui-light",
                                   "--launch", launch_file, "--batch", "local-batch",
                                   "--command-id", "local-launch", ok=False), "prepare local worker")
        selection = self._wjson("local-selection", batch["modelSelection"])
        return [sys.executable, "-B", ROOT / "scripts/t3-flow.py", "bind", *flags,
                "--thread", "other-worker" if use_worktree else thread, "--run", "local-run",
                "--request", prep["clientRequestId"], "--worker", str(worker),
                "--selection", selection], task
