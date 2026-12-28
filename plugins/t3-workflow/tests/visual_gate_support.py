"""Public-CLI fixtures for the visual fidelity gate integration suite."""
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
from unittest.mock import patch
import zlib

from standing_group_support import GroupFixture
from test_flow import FlowFixture, ROOT, SCOPE
from test_standing_groups import MERGE

BASELINE = "f5739c8e50a3c0a915f97ca47eb4962dcc5a13c3"
PROJECT = ROOT.parents[1]
BRANCH = "feat/x"
VISUAL = "VISUAL_GATE=required"
STATE = "t3-workflow-state.json"
MARKER = "t3-visual-gate.json"
DIMENSIONS = ("proportion", "spacing", "navigation", "clipping", "theme", "settled", "chrome")
PLAN = dict(platform="desktop", fixedSize=True, prototypeViewport="1280x800",
            viewports=["1280x800", "1800x1100"], states=["expanded"], themes=["light"],
            nonUiPaths=[], rules=dict(betweenSizes="Keep the sidebar visible at intermediate sizes.",
                                     largeWindow="The central list remains readable.",
                                     maxWidthOrCentering="Center the list at a maximum width of 900.",
                                     alignmentSpacing="Keep a 24-point gap at the larger size."))
CELLS = ("1280x800/expanded/light", "1800x1100/expanded/light")


def judge_capabilities(path):
    """Include the shipped defaults for both Judge roles in the offline catalog."""
    path = Path(path)
    caps = json.loads(path.read_text())
    for provider, model, key, value in [
        ("antigravity", "gemini-4-neon", "thought_level", "high"),
        ("codex", "gpt-6.2-sol", "reasoningEffort", "medium"),
    ]:
        if not any(p["providerInstanceId"] == provider for p in caps["providers"]):
            caps["providers"].append(dict(
                providerInstanceId=provider, canRunChildTask=True, canRunCrossProviderChildTask=True,
                models=[dict(id=model, options=[dict(id=key, values=[value], default=value)])]))
    path.write_text(json.dumps(caps))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fields(result):
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def plan_block(plan):
    return "# Layout\n\n```json visual-gate\n" + json.dumps(plan) + "\n```\n"


def image_bytes(width, height, serial, jpeg=False):
    tag = str(serial).encode("ascii")
    if jpeg:
        # Grayscale baseline JPEG. Every block has DC category zero and an EOB.
        def segment(marker, body):
            return bytes((255, marker)) + struct.pack(">H", len(body) + 2) + body

        codes = b"\x01" + b"\0" * 16
        blocks = ((width + 7) // 8) * ((height + 7) // 8)
        scan = b"\0" * (blocks // 4)
        if blocks % 4:
            scan += bytes(((1 << (8 - 2 * (blocks % 4))) - 1,))
        return (b"\xff\xd8" + segment(0xFE, tag) + segment(0xDB, b"\0" + b"\x01" * 64)
                + segment(0xC0, struct.pack(">BHHBBBB", 8, height, width, 1, 1, 17, 0))
                + segment(0xC4, b"\0" + codes + b"\x10" + codes)
                + segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + scan + b"\xff\xd9")

    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff))

    row = b"\0" + bytes((serial % 256,)) * width
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"tEXt", b"Fixture\0" + tag)
            + chunk(b"IDAT", zlib.compress(row * height, 1)) + chunk(b"IEND", b""))


def judge_reply(run, *, failed=False, cells=CELLS):
    result = dict(v=1, nonce=run["nonce"], captureDigest=run["captureDigest"],
                  verdict="FAIL" if failed else "PASS", findings=[],
                  cells=[dict(cell=cell, observed="The sidebar and a settled list are visible.",
                              dimensions=dict.fromkeys(DIMENSIONS, "pass")) for cell in cells])
    if failed:
        result["cells"][0]["dimensions"]["spacing"] = "fail"
        result["findings"].append(dict(id="F1", cell=cells[0], dimension="spacing", kind="spacing",
                                       scope="localized", severity="blocking",
                                       evidence="The list begins flush with the window frame."))
    return result


class Commands:
    def invoke(self, argv, *, at=None, env=None, stdin=None):
        return subprocess.run(argv, cwd=at or self.worker, env=env, input=stdin,
                              capture_output=True, text=True, timeout=20)

    def python(self, script, *args, **kwargs):
        return self.invoke([sys.executable, "-B", script, *args], **kwargs)

    def success(self, result, description="fixture command"):
        self.assertEqual(result.returncode, 0, f"{description}: {result.stdout}{result.stderr}")
        return result

    def object(self, result):
        self.success(result)
        return json.loads(result.stdout)

    def git(self, *args, at=None):
        return self.success(self.invoke(["git", *args], at=at)).stdout.strip()

    def head(self, at=None):
        return self.git("rev-parse", "HEAD", at=at)

    def gitdir(self, at=None):
        return Path(self.git("rev-parse", "--absolute-git-dir", at=at))

    def flow_path(self):
        coordinator = getattr(self, "scope", "coord")
        task = "task-1" if hasattr(self, "scope") else "T42"
        for path in (self.gitdir(self.repo) / "t3-flow-v1").glob("*.json"):
            body = json.loads(path.read_text())
            if body.get("coordinator") == coordinator and body.get("task") == task:
                return path
        self.fail("Cannot find the task's persisted flow record")

    def marker(self, at=None):
        return self.gitdir(at) / MARKER

    def statefile(self, at=None):
        return self.gitdir(at) / STATE

    def commit(self, path, content="new content\n"):
        file = self.worker / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        self.git("add", "--", path)
        self.git("commit", "-qm", path)
        return self.head()

    def remote(self):
        remote = self.home / "origin.git"
        self.git("init", "--bare", "-q", remote)
        self.git("remote", "add", "origin", remote)
        return remote

    def legacy(self):
        archive = self.home / "baseline"
        if not archive.exists():
            archive.mkdir()
            payload = subprocess.check_output(
                ["git", "archive", BASELINE, "plugins/t3-workflow", "plugins/t3-cr-loop"],
                cwd=PROJECT, timeout=20)
            with tarfile.open(fileobj=io.BytesIO(payload)) as tree:
                tree.extractall(archive)
        return archive / "plugins/t3-workflow"

    def shell(self, script, *args, **kwargs):
        return self.invoke(["bash", script, *args], **kwargs)

    def wf(self, op, *args, at=None, root=ROOT, body=None):
        return self.shell(root / "scripts/t3-workflow-state.sh", op, *args, at=at,
                          stdin=json.dumps(body) if body is not None else None)

    def update(self, op, gate_id, revision, payload):
        return self.wf("update-visual-gate", "--op", op, "--gate-id", gate_id,
                       "--expected-revision", str(revision), "--json", json.dumps(payload))

    def section(self):
        return json.loads(self.statefile().read_text())["visualGate"]

    def visual(self, *args, reason=None, code=None, at=None, env=None):
        result = self.python(ROOT / "scripts/t3-visual-gate.py", *args, at=at, env=env)
        try:
            value = json.loads(result.stdout)
        except ValueError:
            self.fail(f"{args[0]} must return visual gate JSON: {result.stdout!r} {result.stderr!r}")
        self.assertIsInstance(value, dict)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
        expected = code if code is not None else int(reason is not None)
        self.assertIn("ok", value, f"{args[0]} must return a visual gate result: {value}")
        self.assertEqual(result.returncode, expected, value)
        self.assertIs(value["ok"], expected == 0, value)
        if reason is not None:
            self.assertEqual(value["reason"], reason)
        if expected == 1:
            self.assertLessEqual({"reason", "message", "next"}, value.keys())
        return value

    def check(self, status, reason, *args, at=None):
        code = 0 if status in ("pass", "waived", "not_required") else 1
        result = self.visual("check", *args, reason=reason, code=code, at=at)
        self.assertEqual(result["status"], status)
        self.assertLessEqual({"next", "runId", "waiverId", "fingerprint"}, result.keys())
        return result

    def hook(self, command, *, at=None, root=ROOT, env=None, malformed=False):
        payload = dict(hook_event_name="PreToolUse", tool_name="Bash",
                       cwd=str(at or self.worker), tool_input={"command": command})
        return self.python(root / "scripts/t3-test-gate.py", "hook", at=at, env=env,
                           stdin="{" if malformed else json.dumps(payload))

    def deny(self, command, code="push_visual_gate", *, at=None, reason=None):
        result = self.success(self.hook(command, at=at))
        reply = json.loads(result.stdout or "{}")
        output = reply.get("hookSpecificOutput", {})
        self.assertEqual(output.get("permissionDecision"), "deny", command)
        self.assertIn("visual gate", output["permissionDecisionReason"])
        self.assertIn(code, output["permissionDecisionReason"])
        if reason:
            self.assertIn(reason, output["permissionDecisionReason"])

    def allow(self, command, *, at=None):
        result = self.success(self.hook(command, at=at))
        if result.stdout.strip():
            self.assertNotEqual(json.loads(result.stdout).get("hookSpecificOutput", {})
                                .get("permissionDecision"), "deny", command)

    def linked(self, name="child"):
        path = self.home / name
        self.git("worktree", "add", "-qb", f"feat/{name}", path)
        return path

    def workflow_child(self, path, op, *, terminal="completed"):
        record = dict(canonicalWorktreePath=str(path), branch=f"feat/{path.name}",
                      headSha=self.head(path), disposition="active")
        if op == "upsert-delegate":
            record.update(taskId=f"delegate-{path.name}", role="BLUE", step="implement",
                          hasWorktree=True, generation=1, terminalState=terminal)
        if op == "upsert-replay":
            record["owner"] = "host-helper"
        return self.wf(op, body=record)

    def cr(self, *args, root=ROOT):
        return self.shell(root.parent / "t3-cr-loop/scripts/t3-cr-state.sh", *args)

    def configure_cr(self):
        model = dict(providerInstanceId="codex", model="gpt-6.2-sol",
                     effortKey="reasoningEffort", effort="medium")
        config = dict(version=1, authorizedProviders=["codex"], defaultReviewer=model,
                      council=dict(effortMode="per-model", reviewers=[model]))
        self.success(self.cr("config-set", "--file", self.file("cr-config", config)))

    def cr_ready(self):
        clean = self.file("clean-review", dict(summary="Clean", verdict="clean", findings=[],
                                               step_back=[], out_of_scope=[]))
        self.success(self.cr("init"))
        for purpose in ("initial-full", "confirmation-full"):
            round_dir = fields(self.success(self.cr("prepare", "--purpose", purpose, "--mode", "full",
                                                   "--base", "main", "--slots", "s1",
                                                   "--owner", "fixture")))["ROUND_DIR"]
            slot = (round_dir, "--slot", "s1", "--attempt", "1", "--owner", "fixture")
            self.success(self.cr("claim-slot", *slot, "--provider", "codex", "--model", "fixture",
                                 "--options-json", "{}"))
            task = f"review-{purpose}"
            self.success(self.cr("record-dispatch", *slot, "--task-id", task, "--child-thread-id", task))
            self.success(self.cr("record-result", *slot, "--task-id", task, "--input", clean))
            self.success(self.cr("finish", round_dir, "--merged", clean))
        self.success(self.cr("mark-converged", "--base", "main"))

    def final_gate(self, *, root=ROOT):
        return self.cr("verify-final-gate", "--base", "main", root=root)

    def move_head_on_read(self, new_head):
        """A git wrapper returns the initial HEAD and advances it before the next read."""
        directory = self.home / "head-race"
        directory.mkdir()
        marker = directory / "moved"
        binary = shlex.quote(shutil.which("git"))
        script = directory / "git"
        script.write_text(
            "#!/bin/sh\n"
            f'{binary} "$@" || exit $?\n'
            'parsing=0\n'
            'for arg do\n'
            '  case "$arg" in\n'
            '    rev-parse) parsing=1 ;;\n'
            '    HEAD|HEAD"^{commit}")\n'
            f'      if [ "$parsing" = 1 ] && [ ! -f {shlex.quote(str(marker))} ]; then\n'
            f'        : > {shlex.quote(str(marker))}\n'
            f'        {binary} -C {shlex.quote(str(self.worker))} update-ref HEAD '
            f'{shlex.quote(new_head)} || exit $?\n'
            '      fi ;;\n'
            '  esac\n'
            'done\n')
        script.chmod(0o700)
        return dict(os.environ, PATH=f"{directory}{os.pathsep}{os.environ['PATH']}"), marker

    def audited_hook(self, root, command, **kwargs):
        """Count reads and Git subprocesses identically against each plugin version."""
        script_dir = self.home / "audit-hooks"
        script_dir.mkdir(exist_ok=True)
        log = script_dir / "counts"
        log.write_text("")
        (script_dir / "sitecustomize.py").write_text(
            "import os, sys\n"
            "fd = os.open(os.environ['VISUAL_AUDIT'], os.O_WRONLY | os.O_APPEND)\n"
            "def audit(event, args):\n"
            "    if event == 'open':\n"
            "        os.write(fd, b'open\\n')\n"
            "sys.addaudithook(audit)\n")
        git = script_dir / "git"
        git.write_text("#!/bin/sh\n"
                       'printf "%s\\n" git >> "$VISUAL_AUDIT"\n'
                       f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
        git.chmod(0o700)
        env = dict(os.environ, PYTHONPATH=str(script_dir), VISUAL_AUDIT=str(log),
                   PATH=f"{script_dir}{os.pathsep}{os.environ['PATH']}")
        result = self.hook(command, root=root, env=env, **kwargs)
        counts = log.read_text().splitlines()
        return (result.returncode, result.stdout, result.stderr), (counts.count("open"), counts.count("git"))


class Evidence(Commands):
    def contract_file(self, plan=None, *, text=None):
        path = self.home / "locked-contract.md"
        path.write_text(text if text is not None else plan_block(PLAN if plan is None else plan))
        return path

    def design(self):
        path = self.home / "locked-design.png"
        if not path.exists():
            path.write_bytes(image_bytes(1280, 800, 0))
        return path

    def install_contract(self, plan=None, *, reason=None, source="--file", path=None):
        return self.visual("contract", source, path or self.contract_file(plan),
                           "--design", self.design(), reason=reason)

    def images(self, *, serial=1, scale=1, cells=CELLS, jpeg=False):
        folder = self.home / "captures"
        folder.mkdir(exist_ok=True)
        items = []
        for index, cell in enumerate(cells):
            w, h = map(int, cell.split("/")[0].split("x"))
            ext = "jpg" if jpeg else "png"
            path = folder / f"{serial}-{index}-{scale}.{ext}"
            path.write_bytes(image_bytes(w * scale, h * scale, 2 * serial + index, jpeg=jpeg))
            items.append(dict(cell=cell, path=str(path), settledBy="The list stopped updating.",
                              chromeComplete=True))
        return items

    def capture(self, items=None, *, reason=None, serial=1, env=None):
        return self.visual("capture", "--file",
                           self.file("capture.json", {"captures": self.images(serial=serial)
                                                     if items is None else items}),
                           reason=reason, env=env)

    def start_judge(self, name="judge-1", role="UI_A", *, receipt=True, reason=None):
        if receipt and role == "CR_REVIEWER":
            self.configure_cr()
        if receipt:
            self.batch(name, role)
        return self.visual("judge-start", "--batch", name, reason=reason)

    def register_judge(self, run, *, task="judge-task", **changes):
        record = dict(role=run["role"], step="visual-judge", generation=1, taskId=task,
                      clientRequestId=run["clientRequestId"], hasWorktree=False,
                      headSha=run["headSha"], terminalState="completed", disposition="active")
        record.update(changes)
        self.success(self.wf("upsert-delegate", body=record))

    def record_run(self, run, *, task="judge-task", failed=False, reply=None, reason=None, fenced=False):
        body = judge_reply(run, failed=failed) if reply is None else reply
        path = self.home / "judge-reply.json"
        content = body if isinstance(body, str) else json.dumps(body)
        path.write_text(f"```json\n{content}\n```\n" if fenced else content)
        return self.visual("record-run", "--task", task, "--reply", path, reason=reason)

    def judge(self, *, number=1, failed=False, role="UI_A"):
        run = self.start_judge(f"judge-{number}", role)
        task = f"judge-task-{number}"
        self.register_judge(run, task=task)
        return self.record_run(run, task=task, failed=failed)

    def waiver_input(self, cause=None):
        return dict(after=[dict(finding="F1", path=self.images(serial=999)[0]["path"])],
                    cause=cause or dict(type="os-framework-limit", summary="System spacing constraint.",
                                        framework="FixtureUI", version="17.2",
                                        source="https://example.invalid/framework"))

    def request_waiver(self, body=None, *, reason=None):
        return self.visual("waiver-request", "--file", self.file("waiver.json",
                           self.waiver_input() if body is None else body), reason=reason)


class VisualFixture(Evidence, FlowFixture):
    def setUp(self):
        super().setUp()
        judge_capabilities(self.caps)
        isolation = patch.dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                               GIT_ALLOW_PROTOCOL="file", T3_FLOW_AUTO_DELIVER="0",
                               XDG_CONFIG_HOME=str(self.home / ".config"))
        isolation.start()
        self.addCleanup(isolation.stop)

    def standalone(self, *, required=True, stage="stage2-implementing", force=False, at=None, **meta):
        task = dict(self.meta, workflowTier="small-direct", planDocRef=str(self.contract_file()))
        task.pop("coordinatorThreadId")
        if required:
            task["uiConstraints"] = VISUAL
        task.update(meta)
        args = ("--force",) if force else ()
        return self.success(self.wf("init", *args, body=dict(stage=stage, taskMeta=task), at=at))

    def flow_start(self, *, required=True, direct=False, plan=None, activation="explicit", existing=False):
        if required:
            if activation == "mockup":
                self.meta["uiMockupRef"] = str(self.design())
            else:
                self.meta["uiConstraints"] = VISUAL
        if direct:
            self.meta["workflowTier"] = "small-direct"
        if existing:
            self.launch["workspace"] = dict(type="existing_worktree", worktreePath=str(self.worker))
        card = self.prepare(1)
        self.bind("r1")
        metadata = dict(self.meta, taskThreadId="worker", planDocRef=plan or str(self.contract_file()))
        if plan:
            metadata["planCommitSha"] = self.head()
        self.success(self.wf("init", body=dict(stage="stage2-implementing" if direct
                                               else "stage1-planning", taskMeta=metadata)))
        return card

    def standard_launch(self, *, with_sha=False):
        self.meta["uiConstraints"] = VISUAL
        self.launch.update(strategy="standard", plan=["Adjust spacing", "Check the large window"],
                           risk=dict(v=1, signals=[], complexity="low", impact="low", exposure="low",
                                     recoverability="high", uncertainty="low"))
        self.prepare(1)
        self.bind("r1")
        status = self.cli("status", *SCOPE)
        meta = dict(self.meta, taskThreadId="worker",
                    planDocRef="standard:" + status["standard"]["planDigest"])
        if with_sha:
            self.commit("design.md", plan_block(PLAN))
            meta["planCommitSha"] = self.head()
        self.success(self.wf("init", body=dict(stage="stage2-implementing", taskMeta=meta)))

    def check_plan_enforcement(self, reason):
        """Probe Stage 2 in the same fixture without changing its publish phase."""
        previous = self.statefile().read_bytes()
        try:
            self.success(self.wf("patch", body={"stage": "stage1-planning"}))
            ready = self.wf("check-stage-ready", "--for", "stage2")
            patch_result = self.wf("patch", body={"stage": "stage2-implementing"})
            if reason is None:
                self.success(ready)
                self.success(patch_result)
            else:
                self.assertEqual(ready.returncode, 1, ready.stdout + ready.stderr)
                self.assertIn(reason, ready.stdout)
                self.assertNotEqual(patch_result.returncode, 0, patch_result.stdout)
                self.assertIn(reason, patch_result.stdout + patch_result.stderr)
        finally:
            self.statefile().write_bytes(previous)

    def stage2(self):
        self.consume(self.child("result"))
        self.prepare(2)
        self.bind("r2")
        self.success(self.wf("patch", body={"stage": "stage2-implementing"}))

    def calibrate(self):
        return self.success(self.wf("record-calibration", body=dict(
            status="passed", alignmentSummary="Aligned", verifiedTests=["unit"], crFocusNotes=["layout"])))

    def stage3(self):
        self.calibrate()
        self.consume(self.child("result"))
        self.prepare(3)
        self.bind("r3")
        self.success(self.wf("patch", body={"stage": "stage3-cr-pr"}))

    def completed(self, *, url=None):
        sha = self.head()
        cr = dict(verifiedSha=sha, reviewedBaseSha=self.sha, lastReviewedHead=sha,
                  publishStatus="published" if url else "local-only")
        if url:
            cr["prUrl"] = url
        self.success(self.wf("patch", body=dict(stage="completed", crState=cr)))

    def pause_flow(self, *, options=None, kind="blocked"):
        body = dict(event=kind, summary="Waiting for a decision.")
        if kind == "failed":
            body["retryable"] = True
        if options:
            body.update(event="decision.required", options=options, recommendation=options[0])
        event = self.child("result", "--incident", self.file("incident", body))
        self.assertEqual(self.consume(event)["action"], "hold")
        return event

    def resolution(self, stage, text, *args, ok=True):
        path = self.home / "resolution.txt"
        path.write_text(text)
        return self.prepare(stage, "--resolution", str(path), *args, batch="resume", ok=ok)

    def flow_record(self):
        return json.loads(self.flow_path().read_text())


class VisualGroup(Evidence, GroupFixture):
    def setUp(self):
        super().setUp()
        judge_capabilities(self.caps_file)
        self.env.update(XDG_CONFIG_HOME=str(self.home / ".config"),
                        GIT_ALLOW_PROTOCOL="file", GIT_AUTHOR_EMAIL="test@example.invalid",
                        GIT_COMMITTER_EMAIL="test@example.invalid")
        self.scope_args = ("--coordinator", self.scope, "--task", "task-1", "--project", "proj-1",
                           "--group", self.gid, "--dispatcher-thread", self.dispatcher, "--epoch", "1")

    def invoke(self, argv, *, at=None, env=None, stdin=None):
        return super().invoke(argv, at=at, env=env or self.env, stdin=stdin)

    def file(self, name, body):
        return self._wjson(name, body)

    def submit_command(self, command, payload=None, *, root=ROOT):
        args = ["--payload", self.file("payload", payload)] if payload is not None else []
        return self.group("submit", "--file", self.file("command", command), *args, "--no-send",
                          root=root)

    def queue_launch(self, *, constraint=VISUAL, mockup="", transport="local-v2", root=ROOT, required=True):
        batch = self._batch("task-1", "visual-launch")
        self.selection = batch["modelSelection"]
        meta = dict(taskTitle="Visual task", baseRef="main", targetBranch="main", hasTrellis=False,
                    expectedBaseSha=self.base_sha, completionEvidence=["unit tests"],
                    workflowTier="single-track", tddExemptReason="focused module",
                    implementationAuthorized=True, publishAuthorized=True,
                    coordinatorThreadId=self.dispatcher, modelConfig=batch["modelConfig"])
        if required:
            meta.update(uiConstraints=constraint, uiMockupRef=mockup)
        self.launch_payload = dict(meta=meta, goal="Match the design", dirty="clean", branch="feat/task-1",
                                   workspace=dict(type="existing_worktree", worktreePath=str(self.worker)))
        command = self.command_envelope("launch", "task.launch", transportMode=transport)
        return self.submit_command(command, self.launch_payload, root=root)

    def command_envelope(self, cid, op, **fields):
        return dict(version=1, groupId=self.gid, targetRef="refs/heads/main", commandId=cid,
                    authSource="user-confirmed", evidenceRef="user:1", op=op, taskId="task-1", **fields)

    def prepare_launch(self, *, root=ROOT):
        self.obj(self.group("claim", *self.command_args("launch"), root=root), "claim launch")
        card = self.object(self.python(root / "scripts/t3-flow.py", "prepare", *self.scope_args,
                                      "--stage", "1", "--tier", "ui-light", "--batch", "visual-launch",
                                      "--launch", self.file("launch", self.launch_payload),
                                      "--command-id", "launch", at=self.repo))
        self.request = card["clientRequestId"]
        return card

    def bind_launch(self, *, root=ROOT):
        self.success(self.python(root / "scripts/t3-flow.py", "bind", *self.scope_args,
                                 "--worker", self.worker, "--thread", "W1", "--run", "R1",
                                 "--request", self.request, "--selection", self.file("selection", self.selection),
                                 at=self.repo))
        self.success(self.wf("init", root=root, body=dict(taskMeta=dict(
            self.launch_payload["meta"], taskThreadId="W1", planDocRef=str(self.contract_file())))))
        self.obj(self.group("complete", *self.command_args("launch"), "--no-send", root=root),
                 "complete launch")

    def batch(self, name, roles="UI_A"):
        args = ["--script", ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"] if roles == "CR_REVIEWER" else []
        return self.object(self.python(ROOT / "model-settings/panel.py", "batch", "--repo", self.worker,
                                      "--workflow", self.statefile(), "--capabilities", self.caps_file,
                                      "--id", name, "--roles", roles, *args))

    def merge(self, *, cid="merge", sha=None, root=ROOT, command=None, observation=None):
        sha = sha or self.head()
        url = "https://example.invalid/example/project/pull/42"
        command = self.command_envelope(cid, "pr.merge", expectedHeadSha=sha, prNumber=42,
                                        prUrl=url) if command is None else command
        self.obj(self.submit_command(command, root=root), "submit merge")
        self.obj(self.group("claim", *self.command_args(cid), root=root), "claim merge")
        body = dict(MERGE, prUrl=url, headSha=sha)
        if observation is not None:
            body.update(observation)
        return self.obj(self.group("verify-merge", *self.command_args(cid), "--no-send",
                                   "--pr-observation", self.file("observation", body), root=root),
                        "verify merge")

    def merge_hold(self, result, reason):
        self.assertFalse(result["allowed"], result)
        self.assertIn(reason, result["reasons"])
        self.assertTrue(result["visualGateNext"])
