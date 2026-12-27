"""The marker, the requirement and the one evaluator of the visual gate.

evaluate() is read-only and takes no lock, because its callers can already hold the task and state locks."""
import fcntl
import os
from pathlib import Path
import re
import time

from communication import state
from communication.contracts import decode, encode
from communication.group_store import find_groups, load_verified_frozen_command
from communication.store import peek

from . import fingerprint, judge, waiver
from .contract import Refusal, block_digest, check_mockup, file_sha, parse, source

MARKER, STATE = "t3-visual-gate.json", "t3-workflow-state.json"
# Written by reset with the name of its archive. A new marker or a new state removes it.
RELEASE = "t3-visual-gate.released"
FIELDS = {"v", "owner", "branch", "coordinator", "task"}
OPEN = ("not_required", "pass", "waived")
ACTIVATION = {"visualGate": "required"}
CLI = "t3-visual-gate.py "
AGAIN = "run contract, capture and a new Judge run"
RECAPTURE = (f"run {CLI}capture, then judge again. If the Judge had failed exactly these images, restore the "
             "lost file, or fix the screen and commit first")
NEXT = {
    "marker_invalid": "a person restores the marker file of this worktree",
    "record_missing": "ask the Coordinator to restore the flow record of this task",
    "record_unreadable": "ask the Coordinator to repair the flow record of this task",
    "record_unbound": "work in the worktree that is bound to this task",
    "state_missing": "run t3-workflow-state.sh init in the task worktree, then " + AGAIN,
    "state_unreadable": "run t3-workflow-state.sh init --force in the task worktree, then " + AGAIN,
    "state_mismatch": "check out the task branch, run t3-workflow-state.sh init --force there, then " + AGAIN,
    "leftover_child": "remove this child worktree. Its host works on another task",
    "contract_missing": f"run {CLI}contract",
    "contract_unreadable": f"restore the contract source, or run {CLI}contract again",
    "contract_changed": f"run {CLI}contract, then capture and judge again",
    "design_changed": f"run {CLI}contract, then capture and judge again",
    "fingerprint_changed": f"run {CLI}capture, then judge again",
    "run_missing": f"run {CLI}capture, then {CLI}judge-start --batch ID",
    "captures_not_judged": f"run {CLI}judge-start --batch ID",
    "capture_missing": RECAPTURE,
    "capture_changed": RECAPTURE,
    "reply_missing": RECAPTURE,
    "reply_changed": RECAPTURE,
    "judge_failed": f"fix the screen, commit, then run {CLI}capture. Only if no fix is possible, {CLI}waiver-request",
    "evaluator_error": f"run {CLI}check in the task worktree and read its error",
}


class Closed(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


def launch_source(meta):
    """Why a new launch is gated: mockup, explicit or None."""
    if str(meta.get("uiMockupRef") or "").strip():
        return "mockup"
    return "explicit" if "VISUAL_GATE=required" in re.split(r"[,\s]+", str(meta.get("uiConstraints") or "")) else None


def git_dir(root):
    return Path(state.git(root, "rev-parse", "--absolute-git-dir")).resolve()


def marked(directory):
    return os.path.lexists(os.path.join(directory, MARKER))


def read_marker(directory):
    """The marker of a Git directory, or None without one. A damaged marker raises."""
    if not marked(directory):
        return None
    try:
        with os.fdopen(os.open(os.path.join(directory, MARKER), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
            data = decode(handle.read())
        if (set(data) == FIELDS and data["v"] == 1 and all(isinstance(data[k], str) for k in FIELDS - {"v"})
                and os.path.isabs(data["owner"]) and data["branch"] and bool(data["coordinator"]) == bool(data["task"])):
            return data
    except (OSError, ValueError, TypeError):
        pass
    raise Closed("invalid", "marker_invalid")


def write_marker(directory, record):
    path = Path(directory) / MARKER
    data = dict(v=1, owner=record.get("worker") or record["expectedRoot"], branch=record["branch"],
                coordinator=record["coordinator"], task=record["task"])
    temporary = path.with_name(f".{MARKER}.{os.getpid()}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as handle:
            handle.write(encode(data) + "\n")
        path.with_name(RELEASE).unlink(missing_ok=True)
        os.rename(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _names(marker, record):
    return bool(marker) and (marker["coordinator"], marker["task"]) == (record["coordinator"], record["task"])


def bind_marker(record):
    """After a binding: the marker of this task, or none of another task."""
    directory = git_dir(record["worker"])
    if record.get("visualGate"):
        write_marker(directory, record)
    elif marked(directory):
        try:
            stale = not _names(read_marker(directory), record)
        except Closed:
            return
        if stale:
            (directory / MARKER).unlink()


def children(root):
    """Registered worktrees of the host that still exist. An upsert that commits later copies the marker itself."""
    directory = git_dir(root)
    with os.fdopen(os.open(directory / "t3-workflow-state.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)) as lock:
        deadline = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                state.require(time.monotonic() < deadline, "workflow state is busy")
                time.sleep(0.05)
        path = directory / STATE
        if not os.path.lexists(path):
            return []
        state.require(not path.is_symlink(), "the workflow state is a symlink")
        owned = decode(path.read_bytes())["ownership"]
    paths = [d["canonicalWorktreePath"] for d in owned["allDelegates"] if d["hasWorktree"]]
    paths += [slot["canonicalWorktreePath"] for slot in owned["replaySlots"]]
    return sorted({p for p in paths if p and os.path.lexists(p)})


def activate_late(record):
    """Mark every worktree of the task, then set the stamp. The commit of the record is the activation."""
    path = record["worker"]
    try:
        write_marker(git_dir(path), record)
        for child in children(path):
            path = child
            state.require(state.common(child) == state.common(record["worker"]), "another repository")
            write_marker(git_dir(child), record)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"visual_gate_worktree: cannot mark {path}: {exc}") from None
    record.setdefault("visualGate", {"v": 1, "source": "late"})


def remove_marker(root, scope, task):
    """Remove the marker of one task from a worktree that still exists."""
    try:
        directory = git_dir(root)
        if _names(read_marker(directory), dict(coordinator=scope, task=task)):
            (directory / MARKER).unlink()
    except (Closed, ValueError, OSError):
        pass


def withdraw(record):
    """Remove the markers of an activation that was never committed."""
    if record.get("visualGate") or not marked(git_dir(record["worker"])):
        return
    for path in [*children(record["worker"]), record["worker"]]:
        remove_marker(path, record["coordinator"], record["task"])


def load_state(directory, marker):
    """The live state of the marked task. `marker` tells which task it has to belong to."""
    path = directory / STATE
    if not os.path.lexists(path):
        raise Closed("invalid", "state_missing")
    try:
        state.require(not path.is_symlink(), "symlink")
        data = decode(path.read_bytes())
        meta = data["taskMeta"]
        route = meta["modelConfig"].get("_routing") or {}
        mine = data["taskBranch"] == marker["branch"] and data["worktreeRoot"] == marker["owner"] and (
            not marker["task"] or not route or (route["thread"], route["task"]) == (marker["coordinator"], marker["task"]))
        data["ownership"]["allDelegates"], data["stage"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Closed("invalid", "state_unreadable") from None
    if not mine:
        raise Closed("invalid", "state_mismatch")
    return data


def ended(directory, marker, record):
    if record and record.get("event") == "task.completed":
        return True
    try:
        return load_state(directory, marker)["stage"] in ("completed", "cleaned-up")
    except Closed as exc:
        if exc.reason == "state_unreadable":
            return False
    try:
        archive = directory / Path((directory / RELEASE).read_text().strip()).name
        return decode(archive.read_bytes())["taskBranch"] == marker["branch"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def resolve(root, record=None, refs=(), holder=None):
    """(marker, record, Git directory of the owner) of a required gate, or Closed with the reason why it is not."""
    if record is None:
        marker = read_marker(holder or git_dir(root))
        if marker is None:
            raise Closed("not_required", "no_marker")
        if marker["task"]:
            try:
                record = peek(root, marker["coordinator"], marker["task"])
                bound = record and (record.get("worker") or record.get("expectedRoot"), record["branch"])
            except (OSError, ValueError, KeyError, TypeError):
                raise Closed("invalid", "record_unreadable") from None
            if not record:
                raise Closed("invalid", "record_missing")
            if bound != (marker["owner"], marker["branch"]):
                raise Closed("invalid", "record_unbound")
    else:
        marker = dict(v=1, owner=record["worker"], branch=record["branch"], coordinator=record["coordinator"],
                      task=record["task"])
    if record is not None and not record.get("visualGate"):
        raise Closed("not_required", "activation_uncommitted")
    if not os.path.isdir(marker["owner"]):
        raise Closed("invalid", "state_missing")
    directory = git_dir(marker["owner"])
    if str(Path(root).resolve()) == marker["owner"]:
        branch = state.git(root, "branch", "--show-current")
        if branch and branch != marker["branch"] and marker["branch"] not in refs and ended(directory, marker, record):
            raise Closed("not_required", "released")
    elif marked(directory):
        host = read_marker(directory)
        if (host["branch"], host["coordinator"], host["task"]) != (marker["branch"], marker["coordinator"], marker["task"]):
            raise Closed("invalid", "leftover_child")
    return marker, record, directory


def _evidence(root, commit, phase, section, record, found):
    contract = section["contract"]
    if contract is None:
        raise Closed("missing", "contract_missing")
    try:
        raw, is_file = source(root, contract, commit)
    except (OSError, ValueError):
        raise Closed("invalid", "contract_unreadable") from None
    try:
        same = block_digest(parse(raw), contract["designs"], raw if is_file else None) == contract["digest"]
    except Refusal:
        same = False
    if not same:
        raise Closed("stale", "contract_changed")
    if any(file_sha(design["path"]) != design["sha256"] for design in contract["designs"]):
        raise Closed("stale", "design_changed")
    if phase == "plan":
        raise Closed("pass", "contract_ready")
    found["fingerprint"] = fingerprint.of_commit(root, commit, contract["nonUiPaths"])
    if not section["runs"]:
        raise Closed("missing", "run_missing")
    run, captures = section["runs"][-1], section["captures"]
    found["runId"] = run["taskId"]
    if run["contractDigest"] != contract["digest"]:
        raise Closed("stale", "contract_changed")
    if run["fingerprint"] != found["fingerprint"]:
        raise Closed("stale", "fingerprint_changed")
    if captures["digest"] != run["captureDigest"]:
        raise Closed("missing", "captures_not_judged")
    for path, sha, kind in [(i["path"], i["sha256"], "capture") for i in captures["items"]] + [
            (run["replyPath"], run["replySha256"], "reply")]:
        actual = file_sha(path)
        if actual != sha:
            raise Closed("invalid", kind + ("_changed" if actual else "_missing"))
    try:
        verdict, findings = judge.verdict(Path(run["replyPath"]).read_bytes(), contract, run)
    except Refusal:
        raise Closed("invalid", "reply_changed") from None
    if verdict == "PASS":
        raise Closed("pass", "fresh_pass")
    found["waiverId"] = waiver.covering(record, section["gateId"], run, findings)
    raise Closed("waived", "waiver_covers_findings") if found["waiverId"] else Closed("failed", "judge_failed")


def evaluate(worktree, commit, phase, record=None, refs=(), holder=None):
    """The state of the gate for one commit. `refs` are the branch names that a push names.

    `holder` is the Git directory of the marker if it is not the one of the worktree: a child that nobody registered."""
    found = dict(runId=None, waiverId=None, fingerprint=None)
    try:
        root = Path(worktree).resolve()
        marker, record, directory = resolve(root, record, refs, holder)
        try:
            data = load_state(directory, marker)
        except Closed as exc:
            leftover = exc.reason == "state_mismatch" and str(root) != marker["owner"]
            raise Closed("invalid", "leftover_child") if leftover else exc
        if data.get("visualGate") is None:
            raise Closed("missing", "contract_missing")
        try:
            _evidence(root, commit, phase, data["visualGate"], record, found)
        except (KeyError, TypeError, AttributeError, IndexError):
            raise Closed("invalid", "state_unreadable") from None
    except Closed as exc:
        result = exc
    except Exception:  # An evaluator that cannot answer keeps the gate closed.
        result = Closed("invalid", "evaluator_error")
    return dict(status=result.status, reason=result.reason,
                next="continue" if result.status in OPEN else NEXT[result.reason], **found)


def text(result):
    return f"visual gate {result['status']}: {result['reason']}; next: {result['next']}"


def require_open(worktree, commit, phase, record=None):
    """Raise unless the gate is open. A task without a stamp and a marker costs one lstat."""
    if not (record or {}).get("visualGate") and not marked(git_dir(worktree)):
        return None
    result = evaluate(worktree, commit, phase, record if (record or {}).get("visualGate") else None)
    state.require(result["status"] in OPEN, text(result))
    return result


def accepted(result):
    """The verdict that a publication entry keeps, or None for an ungated task."""
    if result is None or result["status"] not in ("pass", "waived"):
        return None
    proof = {"waiverId": result["waiverId"]} if result["status"] == "waived" else {"runTaskId": result["runId"]}
    return {"status": result["status"], **proof, "fingerprint": result["fingerprint"]}


# Merge evidence. A merge uses only the verdict that a receipt stored in the flow record, never a worktree.

def _repository(url):
    match = re.fullmatch(r"(?:[a-z+]+://[^/]+/|(?:[^/@:]+@)?[^/:]+:)([^/]+/[^/]+?)(?:\.git)?/?", url)
    return match[1] if match else url


def entry_fields(repo, group, command, payload):
    """Extra fields for the group entry of a command that activates the gate, or {}."""
    payload, mockup = payload if isinstance(payload, dict) else {}, ""
    if command["op"] == "task.launch":
        meta = payload.get("meta")
        if not isinstance(meta, dict) or not launch_source(meta):
            return {}
        mode, mockup = command["transportMode"], meta.get("uiMockupRef") or ""
    elif command["op"] in ("task.steer", "task.resolve") and payload == ACTIVATION:
        mode = ((group.get("tasks") or {}).get(command.get("taskId")) or {}).get("transportMode")
    else:
        return {}
    state.require(mode == "local-v2", "visual_gate_transport: uiMockupRef, VISUAL_GATE=required in uiConstraints or a late "
                  "activation gates this task, and only the transport local-v2 can record its evidence")
    check_mockup(mockup)
    try:
        url = state.git(repo, "remote", "get-url", "origin")
    except ValueError:
        url = ""
    return {"visualGateVersion": 1, "sourceRepository": _repository(url)}


def launched_with_gate(repo, group):
    """Tasks of a group that can be gated, from the group file and the frozen commands."""
    def possible(scope, task, prepared=True):
        try:
            record = peek(repo, scope, task)
        except (OSError, ValueError, KeyError, TypeError):
            return True
        # A readable record without a stamp proves that the activation was never committed.
        return bool(record.get("visualGate")) if record else prepared

    found = [c for c in group.get("historicalVisualGates") or [] if possible(c["groupScopeId"], c["taskId"])]
    commands = group.get("commands") or {}
    sources = {e["taskId"]: e["sourceRepository"] for e in commands.values() if e.get("visualGateVersion")}
    for task, source_repository in sources.items():
        launch = commands.get(((group.get("tasks") or {}).get(task) or {}).get("launchCommandId")) or {}
        # A launch that was never prepared cannot own a PR.
        if not possible(group["groupScopeId"], task, launch.get("status") in ("dispatched", "completed", "reconcile_required")):
            continue
        frozen = load_verified_frozen_command(repo, group["groupId"], launch["commandId"], launch["digest"])
        found.append({"groupId": group["groupId"], "groupScopeId": group["groupScopeId"], "taskId": task,
                      "branch": frozen["payload"]["branch"], "sourceRepository": source_repository})
    return found


def _publications(record, url):
    entries = [record.get("completedPublication"), record.get("reportedPublication"), *(record.get("settledPublications") or [])]
    return [e for e in entries if e and url and e.get("prUrl") == url]


def merge_hold(repo, group, command, observation):
    """(reason, next step) that stops this merge, or None."""
    groups = find_groups(repo, target_ref=group["targetRef"])
    gated = {(c["groupScopeId"], c["taskId"]): c for g in groups for c in launched_with_gate(repo, g)}
    if not gated:
        return None
    records = {}
    for key in {*gated, *((g["groupScopeId"], task) for g in groups for task in g.get("tasks") or {})}:
        try:
            records[key] = peek(repo, *key)
        except (OSError, ValueError, KeyError, TypeError):
            records[key] = {}
    url, mine = observation.get("prUrl"), (group["groupScopeId"], command["taskId"])
    named = {key for key, record in records.items() if _publications(record, url)}
    repository, branch = (str(observation.get(k) or "").strip() for k in ("headRepository", "headBranch"))
    if not named and not (repository and branch):
        return "pr_source_missing", "observe the PR again with headRepository (owner/name) and headBranch"
    same_source = {key for key, c in gated.items() if branch.removeprefix("refs/heads/") == c["branch"]
                   and repository.casefold() == c["sourceRepository"].casefold()} if repository and branch else set()
    unreadable = sorted(key[1] for key in gated if not records[key] and (key == mine or key in same_source))
    if unreadable:
        return "visual_gate_record_unreadable", "restore the flow record of " + ", ".join(unreadable)
    owners = {key for key in gated if records[key] and (key == mine or key in (named or same_source))}
    if not owners:
        return None
    # The same task ID in a closed group of this slot or in a sibling stream is still the task of this command.
    if len(owners) > 1 or {key[1] for key in owners} != {command["taskId"]}:
        return "visual_gate_task_mismatch", "submit pr.merge for the owning task " + ", ".join(sorted({k[1] for k in owners}))
    if any(e.get("head") == command["expectedHeadSha"] and (e.get("visual") or {}).get("status") in OPEN[1:]
           for e in _publications(records[owners.pop()], url)):
        return None
    return ("visual_gate_evidence_unavailable", "run t3-flow.py result --pr-published --deliver in the worktree of "
            f"{mine[1]} at this commit, and let the Dispatcher accept the receipt")
