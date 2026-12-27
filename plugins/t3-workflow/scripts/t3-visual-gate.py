#!/usr/bin/env python3
"""Record and check the visual evidence of a gated task. See references/visual-gate.md."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "model-settings"))
from communication import delivery, state
from communication.contracts import decode, encode
from communication.store import peek
from visualgate import captures, contract, fingerprint, gate, judge, waiver
from visualgate.contract import Refusal

SCRIPT = Path(__file__).resolve().with_name("t3-workflow-state.sh")
FIX = "fix the screen, commit, then run capture again"


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"t3-visual-gate: {' '.join(message.split())}\n")


def parser():
    p = Parser(prog="t3-visual-gate", description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    add = commands.add_parser
    add("status").add_argument("--repo", action="store_true", help="list every worktree with visual evidence")
    c = add("contract")
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan")
    source.add_argument("--file")
    c.add_argument("--design", action="append", required=True)
    add("capture").add_argument("--file", required=True)
    start = add("judge-start").add_mutually_exclusive_group(required=True)
    start.add_argument("--batch")
    start.add_argument("--drop", action="store_true")
    c = add("record-run")
    c.add_argument("--task", required=True)
    c.add_argument("--reply", required=True)
    c = add("check")
    c.add_argument("--commit", default="HEAD")
    c.add_argument("--phase", choices=("plan", "publish"), default="publish")
    c.add_argument("--text", action="store_true")
    add("waiver-request").add_argument("--file", required=True)
    c = add("waiver-show")
    c.add_argument("--coordinator", required=True)
    c.add_argument("--task", required=True)
    c = add("push")
    for name in ("--remote", "--commit", "--branch"):
        c.add_argument(name, required=True)
    c.add_argument("--force-with-lease")
    return p


def head_of(root, name="HEAD"):
    return state.git(root, "rev-parse", "--verify", "--end-of-options", name + "^{commit}")


def dirty(root):
    return bool(state.git(root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"))


class Task:
    """The gated task of this worktree and its evidence section."""

    def __init__(self, root):
        self.root = root
        try:
            self.marker, self.record, directory = gate.resolve(root)
            if self.marker["owner"] != str(root):
                raise gate.Closed("invalid", "record_unbound")
            self.state = gate.load_state(directory, self.marker)
        except gate.Closed as exc:
            if exc.status == "not_required":
                raise Refusal("gate_not_required", "this worktree is not gated: " + exc.reason, "continue without it") from None
            raise Refusal(exc.reason, "the gated task cannot be read", gate.NEXT[exc.reason]) from None
        self.meta = self.state["taskMeta"]
        self.section = self.state.get("visualGate") or dict(
            gateId=str(uuid4()), revision=0, contract=None, captures=None, pendingRun=None, runs=[], failedCaptureDigests=[],
            waiverRequest=None)

    def idle(self, reason=None):
        if self.section["pendingRun"]:
            raise Refusal("run_pending", "a Judge run is open", "finish it with record-run, or run judge-start --drop")
        if reason and not self.section["contract"]:
            raise Refusal(reason, "no contract is recorded", "run contract first")

    def update(self, op, payload, head=None):
        if head and head_of(self.root) != head:
            raise Refusal("head_changed", "HEAD moved", "drop an open run with judge-start --drop, then capture again")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "T3_WF_LOCK_HELD"}
        done = subprocess.run(["bash", str(SCRIPT), "update-visual-gate", "--op", op, "--gate-id", self.section["gateId"],
                               "--expected-revision", str(self.section["revision"])], cwd=self.root, input=encode(payload),
                              env=env, capture_output=True, text=True)
        if done.returncode:
            for mark, reason in (("STATE_CONFLICT", "state_conflict"), ("HEAD_CHANGED", "head_changed")):
                if mark in done.stderr:
                    raise Refusal(reason, "the workflow state or HEAD changed at the same time", "repeat the command")
            raise ValueError(done.stderr.strip() or "t3-workflow-state.sh failed")

    def delegates(self, key, value):
        return [d for d in self.state["ownership"]["allDelegates"] if d[key] == value]


def do_contract(root, args):
    task = Task(root)
    task.idle()
    standard = "standard" in (task.record or {}) or task.meta["planDocRef"].startswith("standard:")
    late = bool(task.record) and task.record["visualGate"]["source"] == "late"
    plans, raw_file = contract.in_repo_plans(root, task.meta, standard), None
    if args.plan:
        path = os.path.relpath(os.path.realpath(args.plan), root)
        if path not in plans:
            raise Refusal("contract_not_allowed", f"{args.plan} is no plan of this task in the repository",
                          "use --plan with " + " or ".join(plans) if plans else "use --file with a file outside the checkout")
        commit = task.meta["planCommitSha"]
        try:
            raw = contract.show(root, commit, path) if commit else None
        except ValueError:
            raw = None
        if raw is None:
            raise Refusal("plan_uncommitted", f"{path} is not in planCommitSha", "commit the plan and patch planCommitSha")
        ref = f"{commit}:{path}"
    else:
        ref = os.path.realpath(args.file)
        if (plans and not late) or not os.path.isabs(args.file) or os.path.islink(args.file) or captures.checkout_of(ref):
            raise Refusal("contract_not_allowed", "this task needs --plan, or the file is no absolute path outside every checkout",
                          "use --plan with " + " or ".join(plans) if plans and not late else "move the file out of the checkout")
        try:
            raw = raw_file = Path(ref).read_bytes()
        except OSError:
            raise Refusal("block_missing", f"cannot read {ref}", "create the contract file") from None
    block = contract.parse(raw)
    if raw_file is not None:
        contract.check_file_scope(block, task.meta["uiConstraints"])
    entry = contract.entry(ref, block, contract.read_designs(root, task.meta["uiMockupRef"], args.design), raw_file)
    old = task.section["contract"]
    if old:
        contract.check_additive(old, entry)
    if entry != old:
        task.update("set-contract", entry)
    return dict(gateId=task.section["gateId"], planRef=ref, digest=entry["digest"], cells=contract.cells(entry))


def do_capture(root, args):
    data = decode(Path(args.file).read_bytes())
    entries = data["captures"]
    state.require(set(data) == {"captures"} and isinstance(entries, list) and all(isinstance(e, dict) for e in entries),
                  "the capture file needs one list named captures")
    task = Task(root)
    task.idle("contract_missing")
    if dirty(root):
        raise Refusal("tree_dirty", "the working tree is not clean", "commit, then capture again")
    head = head_of(root)
    items = captures.collect(task.section["contract"], entries)
    print_of = fingerprint.of_commit(root, head, task.section["contract"]["nonUiPaths"])
    digest, old = captures.digest_of(items), task.section["captures"]
    if old and old["fingerprint"] == print_of and digest in task.section["failedCaptureDigests"]:
        raise Refusal("captures_already_failed", "the Judge already failed exactly these images", FIX)
    if dirty(root):
        raise Refusal("tree_dirty", "the working tree changed during the capture", "commit, then capture again")
    task.update("set-captures", dict(digest=digest, headSha=head, fingerprint=print_of, items=items), head)
    return dict(captureDigest=digest, headSha=head, fingerprint=print_of)


def batch_role(task, batch):
    from batches import receipt_path
    from settings import Settings
    route = task.meta["modelConfig"].get("_routing") or {}
    thread, name = task.marker["coordinator"] or route.get("thread", ""), task.marker["task"] or route.get("task", "")
    path = receipt_path(Settings(task.root, thread, name), batch)
    # A task without a flow record can have no recorded scope. Then the batch ID alone identifies the receipt.
    for candidate in [path] if name else path.parent.glob("*.json"):
        try:
            data = decode(candidate.read_bytes()) if not candidate.is_symlink() else {}
            if (data["version"], data["batch"], len(data["targets"])) == (1, batch, 1) and data["roles"] in (["UI_A"], ["CR_REVIEWER"]):
                return data["roles"][0]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    raise Refusal("batch_invalid", "no receipt with exactly one role UI_A or CR_REVIEWER has this batch ID",
                  "run panel.py batch --roles UI_A, then use its ID")


def do_judge_start(root, args):
    task = Task(root)
    section, run = task.section, task.section["pendingRun"]
    if args.drop:
        if not run:
            raise Refusal("run_missing", "no Judge run is open", "run judge-start --batch ID")
        if any(d["terminalState"] == "active" for d in task.delegates("clientRequestId", run["clientRequestId"])):
            raise Refusal("delegate_active", "the delegate is still active", "wait for it, or cancel it and register that")
        task.update("drop-run", {"nonce": run["nonce"]})
        return {"dropped": run["nonce"]}
    if run and run["clientRequestId"] != args.batch:
        task.idle()
    head = head_of(root)
    if not run:
        role = batch_role(task, args.batch)
        if any(r["clientRequestId"] == args.batch for r in section["runs"]):
            raise Refusal("batch_invalid", "this batch already has a recorded run", "create a new batch")
        ready = gate.evaluate(root, head, "plan")
        if ready["status"] not in gate.OPEN:
            raise Refusal(ready["reason"], "the contract is not ready", ready["next"])
        taken, wanted = section["captures"], section["contract"]
        if not taken:
            raise Refusal("captures_missing", "no captures are recorded", "run capture first")
        if ({i["cell"] for i in taken["items"]} != set(contract.cells(wanted)) or dirty(root)
                or taken["fingerprint"] != fingerprint.of_commit(root, head, wanted["nonUiPaths"])
                or any(contract.file_sha(i["path"]) != i["sha256"] for i in taken["items"])):
            raise Refusal("captures_stale", "the captures do not show the present UI files", "commit, then run capture again")
        if taken["digest"] in section["failedCaptureDigests"]:
            raise Refusal("captures_already_failed", "the Judge already failed exactly these images", FIX)
        run = dict(nonce=secrets.token_hex(16), clientRequestId=args.batch, role=role, headSha=head,
                   fingerprint=taken["fingerprint"], contractDigest=wanted["digest"], captureDigest=taken["digest"])
        task.update("start-run", run, head)
    rules = contract.parse(contract.source(root, section["contract"], run["headSha"])[0])["rules"]
    return dict(run, prompt=judge.prompt(section["contract"], rules, section["captures"]["items"], run))


def do_record_run(root, args):
    raw = Path(args.reply).read_bytes()
    task, sha = Task(root), hashlib.sha256(raw).hexdigest()
    for run in task.section["runs"]:
        if (run["taskId"], run["replySha256"]) == (args.task, sha):
            return dict(verdict=run["verdict"], runId=args.task, findings=run["findings"], idempotent=True)
    run = task.section["pendingRun"]
    if not run:
        raise Refusal("run_missing", "no Judge run is open", "run judge-start --batch ID")
    found = task.delegates("taskId", args.task)
    wanted = dict({k: run[k] for k in ("clientRequestId", "role", "headSha")}, step="visual-judge", hasWorktree=False)
    if len(found) != 1 or any(found[0][k] != v for k, v in wanted.items()) or found[0]["terminalState"] not in ("active", "completed"):
        raise Refusal("delegate_mismatch", "the registered delegate does not match the open run",
                      "register it with upsert-delegate, or drop the run")
    if found[0]["terminalState"] == "active":
        raise Refusal("delegate_active", "the delegate is not finished", "wait for it, then set terminalState to completed")
    verdict, findings = judge.verdict(raw, task.section["contract"], run)
    path = waiver.store(waiver.folder(task.section["gateId"]) / f"reply-{run['nonce']}-{sha}.txt", raw)
    task.update("finish-run", dict(run, taskId=args.task, replyPath=path, replySha256=sha, verdict=verdict, findings=findings),
                run["headSha"])
    return dict(verdict=verdict, runId=args.task, findings=findings, idempotent=False)


def do_check(root, args):
    result = gate.evaluate(root, head_of(root, args.commit), args.phase)
    return dict(ok=result["status"] in gate.OPEN, message=gate.text(result), **result)


def do_status(root, args):
    if args.repo:
        return {"worktrees": inventory(root)}
    result = gate.evaluate(root, "HEAD", "publish")
    try:
        marker = gate.read_marker(gate.git_dir(root))
    except gate.Closed:
        marker = None
    required = result["status"] != "not_required"
    if result["reason"] == "no_marker":
        result.update(reason="marker_missing", next="repeat status after the Dispatcher has bound this task")
    return dict(ok=required, message=gate.text(result), required=required, marker=marker, **result)


def inventory(root):
    """Every worktree whose live state an older version of the plugin would refuse."""
    rows = []
    for line in state.git(root, "worktree", "list", "--porcelain").splitlines():
        path = os.path.realpath(line[9:])
        if not line.startswith("worktree ") or not os.path.isdir(path):
            continue
        directory = gate.git_dir(path)
        file = directory / gate.STATE
        raw = file.read_bytes() if file.is_file() else b""
        if b'"visualGate"' not in raw:
            continue
        row = dict(path=path, stateFile=str(file), stage=None, branch=state.git(path, "branch", "--show-current"),
                   command=None, diagnostic="state_unreadable", storedRoot=None)
        rows.append(row)
        try:
            data = decode(raw)
            row.update(stage=data["stage"], storedRoot=data["worktreeRoot"])
            marker = dict(owner=data["worktreeRoot"], branch=data["taskBranch"], coordinator="", task="")
            mark = gate.read_marker(directory) if gate.marked(directory) else None
            record = peek(root, mark["coordinator"], mark["task"]) if mark and mark["task"] else None
            busy = data["mergeState"]["activeMergeIntent"] or any(
                d["terminalState"] == "active" for d in data["ownership"]["allDelegates"])
            away = row["branch"] != data["taskBranch"]
            if data["worktreeRoot"] != path:
                row["diagnostic"] = "worktree_moved"
            elif busy or (away and not gate.ended(directory, marker, record)):
                row["diagnostic"] = "active_work"
            else:
                row.update(diagnostic=None, command=f"bash {shlex.quote(str(SCRIPT))} reset --confirm" + " --force" * away)
        except (gate.Closed, OSError, ValueError, KeyError, TypeError):
            pass
    return rows


def do_waiver_request(root, args):
    data = decode(Path(args.file).read_bytes())
    task = Task(root)
    if not task.record:
        raise Refusal("stage_not_recoverable", "a task without a flow record cannot get a waiver", "fix the finding")
    stage = task.record["command"]["stage"]
    if task.state["stage"] not in delivery.recoverable(task.record, stage):
        target = "stage3-cr-pr" if stage == 3 else "stage2-implementing"
        raise Refusal("stage_not_recoverable", f"a pause in {task.state['stage']} could not be resumed",
                      f"run t3-workflow-state.sh patch --json '{{\"stage\":\"{target}\"}}', then waiver-request again")
    head = head_of(root)
    result = gate.evaluate(root, head, "publish")
    if result["status"] != "failed":
        raise Refusal("waiver_not_needed", gate.text(result), result["next"])
    run = task.section["runs"][-1]
    findings = judge.verdict(Path(run["replyPath"]).read_bytes(), task.section["contract"], run)[1]
    request = waiver.build(task.section["gateId"], run, task.section["captures"], findings, data)
    name, raw = waiver.identity(request), encode(request).encode()
    path = waiver.store(waiver.folder(task.section["gateId"]) / f"{name}.json", raw)
    task.update("set-waiver-request", dict(id=name, path=path, sha256=hashlib.sha256(raw).hexdigest(), runTaskId=run["taskId"]), head)
    return dict(waiverId=name, token=waiver.token(name), path=path, request=request, options=waiver.options(name))


def do_waiver_show(root, args):
    try:
        record = peek(root, args.coordinator, args.task)
        name, request = waiver.live_request(record) if record else (None, None)
    except gate.Closed as exc:
        raise Refusal(exc.reason, "the state of the task cannot be read", gate.NEXT[exc.reason]) from None
    if not name:
        raise Refusal("waiver_missing", "this task has no open waiver request", "check --coordinator and --task")
    return dict(waiverId=name, token=waiver.token(name), options=waiver.options(name), request=request,
                visualWaiver={"request": request})


def do_push(root, args):
    ref, lease = "refs/heads/" + args.branch, []
    state.require(not args.remote.startswith("-"), "invalid --remote")
    if args.branch.startswith(("-", "refs/")) or subprocess.run(["git", "check-ref-format", ref], cwd=root).returncode:
        raise Refusal("branch_invalid", f"{args.branch} is no branch name", "pass the name of the task branch")
    if args.force_with_lease is not None:
        match = re.fullmatch(r"(?:refs/heads/)?(.+):([0-9a-f]{40}(?:[0-9a-f]{24})?)", args.force_with_lease)
        if not match or match[1] != args.branch:
            raise Refusal("lease_invalid", "a lease needs the pushed branch and an explicit SHA", 'use "<ref>:<sha>"')
        lease = [f"--force-with-lease={ref}:{match[2]}"]
    if dirty(root):
        raise Refusal("tree_dirty", "the working tree is not clean", "commit, then push the new commit")
    head = head_of(root)
    if args.commit != head:
        raise Refusal("head_mismatch", f"HEAD is {head}", "push the full SHA of HEAD")
    result = gate.evaluate(root, head, "publish", refs=(args.branch,))
    if result["status"] not in gate.OPEN:
        return dict(ok=False, pushed=False, message=gate.text(result), **result)
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    done = subprocess.run(["git", "push", *lease, args.remote, f"{head}:{ref}"], cwd=root, env=env, capture_output=True,
                          text=True, errors="replace")
    if done.returncode:
        detail = re.sub(r"://[^/@\s]+@", "://", " ".join(done.stderr.split()))[-400:]
        return dict(result, ok=False, pushed=False, reason="push_failed", message=detail, next="fix the remote error, then push again")
    return dict(result, pushed=True)


def main():
    args = parser().parse_args()
    root = Path(state.git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve()
    try:
        result = {"ok": True, **globals()["do_" + args.command.replace("-", "_")](root, args)}
    except Refusal as exc:
        result = dict(ok=False, reason=exc.reason, message=exc.message, next=exc.next)
    print(result["message"] if getattr(args, "text", False) else json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError, subprocess.SubprocessError) as exc:
        detail = f"missing {exc}" if type(exc) is KeyError else str(exc) or type(exc).__name__
        sys.exit(print("t3-visual-gate: " + " ".join(detail.split()), file=sys.stderr) or 2)
