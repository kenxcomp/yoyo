"""The child process of a scan: read one project root once and write its facts as records.

Strictly read-only. It takes no lock, and it reads below a directory only after that directory passed the owner, mode
and symlink check. The basic facts of all groups are written before any worktree is touched.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

from communication import continuation
from communication.contracts import decode, digest, require
from communication.group_store import (
    GROUPS_DIR_NAME, TERMINAL_DECISION_STATUSES, ensure_private_dir, read_private_json,
)
from sidebar.records import FLOW_DIR_NAME, Use, _read_directory, common_directory

from . import checks, pending
from .health import evaluate

STATE_FILE = "t3-workflow-state.json"
GIT_SECONDS = 3
STATE_BYTES = 4 * 1024 * 1024


def _exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _is_usable(directory, notes):
    """True for a private directory. An unsafe one is counted, and nothing below it is read."""
    try:
        if not _exists(directory):
            return False
        ensure_private_dir(directory)
        return True
    except Exception:
        notes.damage(directory.name)
        return False


def scan(root, write):
    """Write the records of one root through write(dict). The kinds are root, failed, none, group, health, done."""
    try:
        os.stat(root)
    except (FileNotFoundError, NotADirectoryError):
        return write({"type": "root", "state": "none"})
    except (OSError, ValueError):
        return write({"type": "root", "state": "failed"})
    try:
        common = common_directory(root)
    except Exception:
        return write({"type": "root", "state": "failed"})
    if common is None:
        return write({"type": "root", "state": "none"})
    # A bare repository, or one whose Git directory has another name, has no parent folder to be named after.
    name = common.parent.name if common.name == ".git" else common.name
    key = hashlib.sha256(os.fsencode(common)).hexdigest()
    write({"type": "root", "state": "repository", "key": key, "name": os.fsencode(name).decode("utf-8", "replace")})
    _Reader(common, key, write).run()


class _Reader:
    def __init__(self, common, key, write):
        self.common, self.key, self.write = common, key, write
        self.records = common / GROUPS_DIR_NAME
        self.notes = checks.Notes()
        self.groups = {}
        self.has_errors = False

    def run(self):
        try:
            for directory in (self.records, self.records / "groups"):
                if _exists(directory):
                    ensure_private_dir(directory)
        except Exception:
            return self.write({"type": "failed"})
        found = self._read_groups()
        if not found:
            # Without a group the other directories mean nothing, so their state gives no notice.
            return self.write({"type": "failed" if self.has_errors else "none"})
        self.usable = {name: _is_usable(self.records / name, self.notes)
                       for name in ("commands", "receipts", "hook-state")}
        flows = self.common / FLOW_DIR_NAME
        self.usable["flows"] = _is_usable(flows, self.notes)
        # A missing flow directory means no flow records. An unsafe one makes every progress unknown.
        self.flows_are_hidden = not self.usable["flows"] and _exists(flows)
        self.receipts_are_hidden = not self.usable["receipts"] and _exists(self.records / "receipts")
        for group in self.groups.values():
            for task in group.tasks.values():
                if task.is_v2 and not task.unreadable:
                    self._read_flow(group, task)
        self._read_receipts()
        # An error in one group never ends the scan of the others.
        for group in list(self.groups.values()):
            try:
                self._write_group(group)
            except Exception:
                self.notes.damage("group")
                del self.groups[group.id]
        for group in self.groups.values():
            try:
                self._write_health(group)
            except Exception:
                self.notes.damage("health")
        self.write({"type": "done", "unreadable": self.notes.unreadable, "unknown": self.notes.unknown})

    def _read_all(self, directory, check, wanted=lambda name: True):
        """_read_directory without the files that a writer removed during the scan."""
        records, errors = _read_directory(directory, check, wanted=wanted)
        errors = [name for name, _error in errors if name == directory.name or _exists(directory / name)]
        if errors:
            self.notes.damage(directory.name)
        return records, errors

    # Groups, flow records and receipts

    def _read_groups(self):
        """Fill self.groups with the active groups. Return the number of usable group records."""
        found = {}

        def check(data, path):
            is_closed = isinstance(data, dict) and data.get("status") == "closed"
            group = checks.check_group(data, path, checks.Notes() if is_closed else self.notes)
            require(group.id not in found, "duplicate groupId")
            found[group.id] = group

        _records, errors = self._read_all(self.records / "groups", check)
        self.has_errors = bool(errors)
        self.groups = {key: group for key, group in found.items() if group.record.get("status") != "closed"}
        return len(found)

    def _read_flow(self, group, task):
        try:
            require(not self.flows_are_hidden, "unsafe flow directory")
            path = self.common / FLOW_DIR_NAME / (digest([group.record["groupScopeId"], task.task_id]) + ".json")
            if _exists(path):
                checks.check_flow(read_private_json(path), path, group, task, self.notes)
        except Exception:
            self.notes.damage("flow")
            task.flow, task.unreadable = None, True

    def _read_receipts(self):
        self.receipts = {group_id: checks.Receipts(available=not self.receipts_are_hidden) for group_id in self.groups}
        self.markers = {group_id: [] for group_id in self.groups}
        if self.usable["receipts"]:
            directory = self.records / "receipts"
            records, errors = self._read_all(directory, lambda data, path: checks.check_receipt(data, path, self.groups),
                                             lambda name: checks.receipt_name(name, self.groups) is not None)
            for name, data in records:
                group_id, kind, _rest = checks.receipt_name(name, self.groups)
                self.receipts[group_id].records[kind].append((name[:-len(".json")], data))
            for name in errors:
                if name == directory.name:
                    for receipts in self.receipts.values():
                        receipts.available = False
                else:
                    group_id, kind, rest = checks.receipt_name(name, self.groups)
                    self.receipts[group_id].damaged.append((kind, rest))
        if self.usable["hook-state"]:
            prefixes = tuple(f"drift-{group_id}-worker-" for group_id in self.groups)
            records, _errors = self._read_all(self.records / "hook-state",
                                              lambda data, path: checks.check_marker(data, path, self.groups),
                                              lambda name: name.startswith(prefixes))
            for _name, data in records:
                self.markers[data["groupId"]].append(data)

    def _envelope(self, group, command_id):
        """The immutable file of a recorded command, read once. None if it does not prove what was asked."""
        if command_id not in group.envelopes:
            envelope = None
            command = group.record["commands"].get(command_id)
            try:
                if command is not None and self.usable["commands"]:
                    require(checks.is_safe_id(command_id), "unsafe command ID")
                    path = self.records / "commands" / f"{group.id}-{command_id}.json"
                    envelope = checks.check_envelope(read_private_json(path), group, command_id, command)
            except Exception:
                self.notes.damage("commands")
            group.envelopes[command_id] = envelope
        return group.envelopes[command_id]

    # Records for the parent

    def _write_group(self, group):
        record = group.record
        try:
            live = _is_live(group, evaluate(group, self.receipts[group.id]))
        except Exception:
            self.notes.damage("health")
            live = True  # Nothing proves that this Coordinator is idle.
        self.write({
            "type": "group", "groupId": group.id, "stream": record.get("stream"), "targetRef": record["targetRef"],
            "leadLink": record.get("leadLink"), "leadThreadId": record["leadThreadId"],
            "environment": record.get("environment"), "updatedAt": record.get("updatedAt"),
            "dispatcher": _dispatcher_state(record), "live": live,
            "tasks": [self._task_facts(group, task) for _id, task in sorted(group.tasks.items())],
            "decisions": self._decisions(group)})

    def _write_health(self, group):
        for task in group.tasks.values():
            if task.is_v2 and task.flow and not task.is_closed and task.flow.get("worker"):
                try:
                    task.worktree = _read_worktree(self, group, task)
                except Exception:
                    self.notes.damage("worktree")
        health = evaluate(group, self.receipts[group.id], self.markers[group.id])
        self.notes.unknown |= health.unknown
        self.write({"type": "health", "groupId": group.id, "live": _is_live(group, health),
                    "problems": [{"sentence": item.sentence, "since": item.since, "task": item.task,
                                  "immediate": item.immediate} for item in health.problems],
                    "tasks": [self._task_facts(group, task) for task in group.tasks.values() if task.worktree]})

    def _launch(self, group, task):
        """The payload of the verified launch command of this task, or an empty one."""
        command_id = task.entry.get("launchCommandId")
        if not command_id:
            return {}
        if not checks.is_safe_id(command_id):
            self.notes.damage("launchCommandId")
            return {}
        own = (self._envelope(group, command_id) or {"command": {}})
        if own["command"].get("op") != "task.launch" or own["command"].get("taskId") != task.task_id:
            return {}
        return own["payload"] if isinstance(own.get("payload"), dict) else {}

    def _task_facts(self, group, task):
        launch, accepted, flow = self._launch(group, task), task.worktree or {}, task.flow or {}
        meta = launch.get("meta") if isinstance(launch.get("meta"), dict) else {}
        intent, view = task.entry.get("cleanupIntent") or {}, task.view
        settled = intent.get("settled") is True or task.entry.get("status") == "settled"
        titles = (meta.get("taskTitle"), accepted.get("title"))
        branches = (flow.get("branch"), accepted.get("branch"), launch.get("branch"))
        return {
            "id": task.task_id, "unreadable": task.unreadable, "closed": task.is_closed, "open": task.is_open,
            "settled": settled, "settledAt": intent.get("settledAt"), "createdAt": _launched_at(task.entry),
            "delivered": not task.is_closed and view.get("status") == "completed",
            "cleaning": bool(intent) and not settled,
            "running": bool(flow.get("run")) if task.is_v2 else view.get("status") != "queued",
            "isV2": task.is_v2, "event": flow.get("event"), "track": _track(flow),
            "title": next(filter(checks.is_text, titles), None),
            "branch": next(filter(checks.is_text, branches), None),
            "prUrls": _pr_urls(group, task, accepted)}

    def _decisions(self, group):
        found = []
        for decision_id, decision in group.record["decisions"].items():
            try:
                if decision.get("status") in TERMINAL_DECISION_STATUSES:
                    continue  # Its answer proves nothing more, so a missing command file is no damage.
                answers = [command for command_id, command in group.record["commands"].items()
                           if pending.names(command, decision_id)
                           and self._answers(group, command_id, command, decision_id)]
                task = group.tasks.get(decision.get("taskId") or "")
                if pending.is_pending(decision_id, decision, task, answers):
                    found.append(self._decision_facts(group, decision_id, decision))
            except Exception:
                self.notes.damage("decisions")
                found.append(self._decision_facts(group, decision_id, decision, damaged=True))
        return found + [self._decision_facts(group, decision_id, decision, damaged=True)
                        for decision_id, decision in group.damaged_decisions.items()]

    def _answers(self, group, command_id, command, decision_id):
        if command.get("status") not in (*pending.ON_ITS_WAY, "completed"):
            return False
        envelope = self._envelope(group, command_id)
        return envelope is not None and pending.names(envelope["command"], decision_id)

    def _decision_facts(self, group, decision_id, decision, *, damaged=False):
        original = note = key = None
        try:
            require(not damaged, "damaged decision")
            note = checks.original_text(group, decision_id, decision)
            key = digest([1, self.key, group.id, decision, note])
            original = {"question": note["summary"], "options": note["options"],
                        "recommendation": note["recommendation"]}
        except Exception:
            self.notes.damage("notifications")
            # No text is accepted for this decision, so the key only has to be stable and unique.
            key = hashlib.sha256(json.dumps([0, self.key, group.id, decision_id]).encode()).hexdigest()
        fields = decision if isinstance(decision, dict) else {}
        task_id = fields.get("taskId")
        return {"id": decision_id, "key": key, "createdAt": fields.get("createdAt"), "original": original,
                "task": task_id if isinstance(task_id, str) and task_id in group.tasks else None}


def _is_live(group, health):
    return health.live or bool(health.problems) or any(map(_has_leftovers, group.tasks.values()))


def _has_leftovers(task):
    if task.unreadable:
        return False
    # health.py decides whether a continuation check is over.
    return any(kind != "continuation_check"
               for kind, _detail in Use(None, {}, task.task_id, task.entry, task.flow or {}).leftovers())


def _launched_at(entry):
    return entry.get("relaunchedAt") or entry.get("createdAt")


def _dispatcher_state(record):
    value = record.get("activeDispatcherThreadId", "")
    return "none" if value is None else "bound" if value.strip() else "unknown"


def _track(flow):
    stage = (flow.get("command") or {}).get("stage")
    return stage if flow.get("direct") is False and not flow.get("standard") and type(stage) is int \
        and 1 <= stage <= 3 else None


def _pr_urls(group, task, accepted):
    """The recorded PR addresses: one is the answer, several contradict each other, None is unknown."""
    if task.unreadable:
        return None
    if accepted.get("prUrl"):
        return [accepted["prUrl"]]
    if task.flow is not None:
        if "publications" in task.gaps:
            return None
        records = [task.flow.get("completedPublication"), task.flow.get("reportedPublication"),
                   *task.flow["settledPublications"][-1:]]
    elif task.is_v2:
        records = []
    else:
        records = [note for note in group.record["notifications"].values() if isinstance(note, dict)
                   and note.get("kind") == "milestone" and note.get("state") == "pr.published"
                   and note.get("taskId") == task.task_id]
    return sorted({item["prUrl"] for item in records if item and checks.is_text(item.get("prUrl"))})


def _read_worktree(reader, group, task):
    """The workflow state of a task, or None without one. Raise if it is not proven to belong to this task."""
    path = task.flow["worker"]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel", "--git-common-dir", "--absolute-git-dir", "HEAD",
         "--symbolic-full-name", "HEAD"], cwd=path, capture_output=True, timeout=GIT_SECONDS,
        env={**env, "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
    require(proc.returncode == 0, "git rev-parse failed")
    lines = os.fsdecode(proc.stdout).split("\n")
    require(len(lines) == 6 and lines[5] == "", "unexpected git rev-parse output")
    top, common, own, head, ref = lines[:5]
    require(os.path.realpath(path) == os.path.realpath(top), "not the root of a worktree")
    require((Path(path) / common).resolve() == reader.common, "a worktree of another repository")
    own = Path(own).resolve()
    require(own == reader.common or own.parent == reader.common / "worktrees", "unexpected Git directory")
    branch = task.flow.get("branch") or reader._launch(group, task).get("branch")
    require(ref.startswith("refs/heads/") and (not branch or ref == "refs/heads/" + branch), "another branch")
    state = _read_state(own / STATE_FILE)
    if state is None:
        return None
    meta = state.get("taskMeta")
    require(isinstance(meta, dict) and checks.is_text(meta.get("taskThreadId"))
            and meta["taskThreadId"] == task.flow.get("thread"), "the state of another task")
    require(os.path.realpath(state["worktreeRoot"]) == os.path.realpath(top)
            and os.path.realpath(state["gitCommonDir"]) == str(reader.common)
            and "refs/heads/" + state["taskBranch"] == ref, "the state of another worktree")
    if not isinstance(state.get("crState", {}), dict):
        reader.notes.damage("crState")
        state["crState"] = {}
    if not checks.is_text(state.get("stage")):
        raise ValueError("invalid stage")
    return {"head": head, "stage": state["stage"], "updatedAt": state.get("updatedAt"),
            "prUrl": continuation.published_pr_url(state), "title": meta.get("taskTitle"),
            "branch": state["taskBranch"]}


def _read_state(path):
    if not _exists(path):
        return None
    require(_is_private_file(path.lstat()), "unsafe state file")
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(handle, "rb") as stream:
        require(_is_private_file(os.fstat(handle)), "unsafe state file")
        raw = stream.read(STATE_BYTES + 1)
    require(len(raw) <= STATE_BYTES, "the state file is too large")
    state = decode(raw)
    require(isinstance(state, dict), "corrupt state file")
    return state


def _is_private_file(found):
    return stat.S_ISREG(found.st_mode) and found.st_uid == os.getuid() and stat.S_IMODE(found.st_mode) == 0o600
