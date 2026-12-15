"""Read-only view of the authoritative Git and workflow snapshots."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from .contracts import ROOT, decode, digest, require


def run(root, *cmd):
    # A parent agent may have an entirely different worktree selected.
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=30,
                          env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    if proc.returncode:
        reasons = [s[7:] for s in proc.stdout.splitlines() if s.startswith("REASON=")]
        raise ValueError(f"{Path(cmd[0]).name} {cmd[2] if cmd[0]=='bash' else cmd[1]} failed"
                         + (" (" + reasons[0][:180] + ")" if reasons else ""))
    # Preserve leading spaces in literal names for NUL-delimited net patch audits.
    return proc.stdout if "-z" in cmd else proc.stdout.strip()


def git(root, *args):
    return run(root, "git", *args)


def common(root):
    return (Path(root) / git(root, "rev-parse", "--git-common-dir")).resolve(strict=True)


def project_key(root):
    # Matches model-settings/settings.py's project identity across linked worktrees.
    return hashlib.sha256(json.dumps(str(common(root))).encode()).hexdigest()


def workflow(root, *args):
    return run(root, "bash", str(ROOT / "scripts/t3-workflow-state.sh"), *args)


def fingerprint(state):
    return digest({k: v for k, v in state.items() if k not in ("updatedAt", "testGate")})


def plan_guard(root, current):
    # Planning-only documents may be uncommitted. Bind the local inputs as well as HEAD.
    meta = current["taskMeta"]
    root = Path(root)
    if meta["hasTrellis"]:
        if not meta["taskDir"]:
            return None
        folder = root / meta["taskDir"]
        paths = [folder / name for name in ("prd.md", "design.md", "implement.md",
                                             "implement.jsonl", "check.jsonl")]
    elif meta["planDocRef"]:
        paths = [root / meta["planDocRef"]]
    else:
        return None
    contents = []
    for path in paths:
        if path.resolve().is_relative_to(root) and path.is_file():
            contents.append(hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            if meta["hasTrellis"]:
                return None
            # External references must be checked by the coordinator.
            contents.append(None)
    return digest([fingerprint(current), contents])


def snapshot(root, gate=None):
    root = Path(root).resolve(strict=True)
    for _ in range(2):
        head = git(root, "rev-parse", "--verify", "HEAD")
        state = decode(workflow(root, "show"))
        require(Path(state["worktreeRoot"]).resolve() == root, "worktree mismatch")
        require(Path(state["gitCommonDir"]).resolve() == common(root), "repository mismatch")
        if gate:
            lines = workflow(root, "check-stage-ready", "--for", gate).splitlines()
            require("READY=1" in lines and "HEAD=" + head in lines, "stage gate failed")
        if (head == git(root, "rev-parse", "--verify", "HEAD") and
                state == decode(workflow(root, "show"))):
            return head, state
    raise ValueError("state changed while reading")


def identity(root, meta, task, coordinator):
    route = meta["modelConfig"]["_routing"]
    require(type(route["version"]) is int and route["version"] == 1 and route["task"] == task and
            route["thread"] == coordinator == meta["coordinatorThreadId"] and
            route["project"] == project_key(root), "model routing scope mismatch")
    require(meta["modelConfig"]["HOST"], "missing HOST")


def scope_hash(meta):
    # Preserve approved inputs across stages. Commit and test details may be refined
    # by the authorized worker, but it must never expand publication permissions.
    fields = ("taskTitle", "targetBranch", "baseRef", "expectedBaseSha", "hasTrellis", "publishAuthorized",
              "completionEvidence", "coordinatorThreadId", "modelConfig")
    inputs = {k: meta[k] for k in fields}
    inputs.update({k: meta.get(k, "") for k in ("uiMockupRef", "uiConstraints")})
    return digest(inputs)


def check_checkout(root, record, head):
    root = Path(root).resolve(strict=True)
    require(project_key(root) == record["project"] and
            Path(git(root, "rev-parse", "--show-toplevel")).resolve() == root and
            git(root, "branch", "--show-current") == record["branch"], "wrong task workspace")
    if record.get("expectedRoot"):
        require(record["expectedRoot"] == str(root), "wrong worktree path")
    git(root, "merge-base", "--is-ancestor", record["base"], head)


def check_owner(root, record, state, *, recovering=False):
    meta = state["taskMeta"]
    identity(root, meta, record["task"], record["coordinator"])
    require(meta["taskThreadId"] == record["thread"] and state["taskBranch"] == record["branch"],
            "wrong thread or branch")
    require(scope_hash(meta) == record["scope"], "approved scope changed")
    # Approval precedes activation/commit. A stopped activation may not have
    # patched the worktree yet. Never apply this exception to a success gate.
    before_activation = (recovering and record.get("activating") and
                         state["stage"] == "stage1-planning" and not meta["implementationAuthorized"])
    require(before_activation or meta["implementationAuthorized"] == record["authorized"],
            "authorization changed")
    require(meta["workflowTier"] == record["workflowTier"], "workflow changed")
    for key, expected in record.get("standardInputs", {}).items():
        require(digest(meta[key]) == expected, "approved Standard input changed")
    require(meta["workflowTier"] != "single-track" or meta["tddExemptReason"].strip(),
            "missing TDD exemption")
    require(not state["mergeState"]["activeMergeIntent"] and
            all(d["terminalState"] != "active" for d in state["ownership"]["allDelegates"]),
            "unsettled work")


def check_transition(record, stage):
    require(stage in (2, 3) and not record["direct"] and "standard" not in record, "invalid transition")
    root = record["worker"]
    head, state = snapshot(root, "stage" + str(stage))
    check_checkout(root, record, head)
    check_owner(root, record, state)
    source = {2: "stage1-planning", 3: "stage2-calibrated"}[stage]
    require(state["stage"] == source, "stale stage transition")
    require(head == record["readyHead"] and fingerprint(state) == record["guard"],
            "state drift since completion")
    return state


def verify_success(record, event):
    stage = event["stage"]
    final = record["direct"] or "standard" in record or stage == 3
    require(event["event"] == ("task.completed" if final else "stage.completed"),
            "unexpected completion")
    root = record["worker"]
    gate = None if record["direct"] else ("stage2" if stage == 1 and "standard" not in record else "stage3")
    head, state = snapshot(root, gate)
    require(head == event["head"], "result does not match HEAD")
    check_checkout(root, record, head)
    check_owner(root, record, state)
    require(record["authorized"], "implementation not authorized")
    tg = state.get("testGate") or {}
    require(tg.get("activeRun") is None, "final-gate test run still in progress")
    require(tg.get("pendingFailureDiagnosis") is None,
            "unresolved final test failure diagnosis required")
    has_code_defect = any(
        f.get("headSha") == head and f.get("causeCategory") in
        ("focused-scope-gap", "cross-module-regression", "red-spec-mismatch")
        for f in (tg.get("failureHistory") or [])
    )
    require(not has_code_defect,
            "diagnosed final test code defect on current HEAD requires a new commit")
    if final:
        head_failures = [f for f in (tg.get("failureHistory") or []) if f.get("headSha") == head]
        if head_failures:
            fail_by_suite = {}
            for f in head_failures:
                ch = f.get("commandHash") or ""
                ts = f.get("diagnosedAt") or f.get("failedAt") or ""
                if ts >= fail_by_suite.get(ch, ""):
                    fail_by_suite[ch] = ts
            pass_by_suite = {}
            for r in (tg.get("verifiedFullRuns") or []):
                if r.get("headSha") != head:
                    continue
                ch = r.get("commandHash") or ""
                ts = r.get("recordedAt") or ""
                if ts >= pass_by_suite.get(ch, ""):
                    pass_by_suite[ch] = ts
            for ch, fail_ts in fail_by_suite.items():
                pass_ts = pass_by_suite.get(ch, "")
                require(
                    bool(pass_ts) and pass_ts >= fail_ts,
                    "failed final-gate suite on current HEAD has not been re-verified after diagnosis",
                )
    if record.get("recoveryTest") and stage >= 2:
        require(any(s.startswith("recovery:") and s[9:].strip() for s in
                    state["planCalibration"]["verifiedTests"]), "missing recovery verification")
    if final:
        cr = state["crState"]
        require(state["stage"] == "completed" and cr["verifiedSha"] == head,
                "final verification missing")
        require(not git(root, "status", "--porcelain=v1", "--untracked-files=all",
                        "--ignore-submodules=none"), "dirty delivery")
        if not record["direct"]:
            require(cr["lastReviewedHead"] == head and cr["reviewedBaseSha"], "review missing")
            git(root, "merge-base", "--is-ancestor", cr["reviewedBaseSha"], head)
        if "standard" in record:
            from policy.standard import verify
            verify(record, state, head)
        if state["taskMeta"]["publishAuthorized"]:
            require(cr["publishStatus"] == "published" and cr["prUrl"].startswith("https://"),
                    "publication not verified")
        else:
            require(cr["publishStatus"] == "local-only" and not cr["prUrl"], "unexpected publication")
    else:
        require(state["stage"] == {1: "stage1-planning", 2: "stage2-calibrated"}[stage],
                "invalid source stage")
        meta = state["taskMeta"]
        if stage == 1:
            require(meta["planCommitSha"] == head or
                    (not meta["hasTrellis"] and meta["planDocRef"] and not meta["planCommitSha"]),
                    "plan not bound to HEAD")
    return state


def project(state, role):
    meta = state["taskMeta"]
    if role == "coordinator":
        return dict(stage=state["stage"], branch=state["taskBranch"],
                    calibration=state["planCalibration"]["status"], delivery=state["crState"])
    if role in ("red", "blue"):
        sha = state["mergeState"]["contractSha"]
        require(sha and state["stage"] == "stage2-implementing" and
                meta["implementationAuthorized"] and meta["workflowTier"] == "tdd",
                "contract not ready")
        brief = dict(contractSha=sha, goal=meta["taskTitle"], testScope="focused-only",
                     owns="implementation + unit tests" if role == "blue" else "business integration tests")
        if role == "red":
            brief.update(testCommand=meta["testCommand"], expectedTestIds=meta["expectedTestIds"])
        return brief
    require(role in ("stage2", "stage3"), "unknown projection")
    keys = ["taskTitle", "targetBranch", "baseRef", "expectedBaseSha", "taskDir", "planDocRef",
            "planCommitSha", "hasTrellis", "implementationAuthorized", "publishAuthorized",
            "workflowTier", "coordinatorThreadId", "testCommand", "expectedTestIds",
            "completionEvidence", "uiMockupRef", "uiConstraints"]
    data = {key: meta[key] for key in keys if meta[key] != ""}
    data["buildOutputs"] = [b["path"] for b in state["ownership"]["buildOutputs"]
                            if b["disposition"] != "cleaned"]
    data["testScope"] = (state.get("testGate") or {}).get("scope", "focused-only")
    if role == "stage3":
        data["crFocusNotes"] = state["planCalibration"]["crFocusNotes"]
    else:
        data["tddExemptReason"] = meta["tddExemptReason"]
    return data
