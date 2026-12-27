"""Show what tasks and other tools left on this disk. `survey` runs in the scan child, `run` in the command.

It reads files and never takes a lock, starts Git or writes.
"""
from collections import Counter, defaultdict
import os
from pathlib import Path
import time

from communication.contracts import decode, require

from . import discovery, paths, scan
from .reconcile import Tree, parents

OUTPUTS = ("active_output", "retained_output", "orphan_output")
WORKTREES = ("awaiting_qa", "settled_worktree", "unproven_settlement")
EXTERNAL = "external"
CATEGORIES = (*OUTPUTS, *WORKTREES, EXTERNAL)
_HOME_FOLDERS = ("Library/Developer/Xcode/DerivedData", "Library/Developer/CoreSimulator/Devices", ".t3/userdata",
                 ".claude", ".codex")
_SYSTEM_FOLDERS = tuple(f"Library/Developer/CoreSimulator/{name}" for name in ("Images", "Cryptex", "Profiles/Runtimes"))
_LOCAL = "local"
_NO_SIZE = {"allocatedBytes": 0, "complete": False}


# ---- child: tasks ----
class _Survey:
    def __init__(self, cwd):
        self.rows, self.notes = {}, []
        commons, notes = discovery.repositories(_common_at(cwd))
        self.notes += notes
        self.intents, self.delivered = defaultdict(list), defaultdict(set)
        for common in commons:      # It grows: the group of a task can belong to another repository.
            self._groups(common)
            self._flows(common)
            targets = [_common_at(path, only=True) for path in self.intents if os.path.isdir(path)]
            commons += [found for found in dict.fromkeys(targets) if found and found not in commons]
        self.states = {}        # Git directory -> readable state
        self.places = {}        # worktree -> (repository, Git directory)
        for common in commons:
            self._checkouts(common)

    def _each(self, folder, what):
        """The decoded JSON files of a folder. A bad file gives one note."""
        if not os.path.isdir(folder):
            return
        for entry in sorted(folder.glob("*.json")):
            try:
                data = decode(discovery.read(entry))
                require(isinstance(data, dict), "not an object")
                yield entry, data
            except discovery.ERRORS:
                self.notes.append(f"{entry}: the {what} cannot be read")

    def _groups(self, common):
        from communication.group_store import GROUPS_DIR_NAME
        for entry, group in self._each(Path(common) / GROUPS_DIR_NAME / "groups", "group record"):
            for task in (group.get("tasks") or {}).values():
                try:
                    intent = task.get("cleanupIntent")
                    if intent and intent["environmentId"] == _LOCAL:
                        self.intents[os.path.realpath(intent["expectedWorktree"])].append(
                            {"repository": paths.repository_folder(str(common)), "group": group["groupId"],
                             "command": intent["commandId"], "task": intent["taskId"],
                             "settled": bool(intent.get("settled")),
                             "stateId": (intent.get("buildOutputCheck") or {}).get("stateId")})
                except discovery.ERRORS:
                    self.notes.append(f"{entry}: a cleanup of this group cannot be read")

    def _flows(self, common):
        for _entry, flow in self._each(Path(common) / "t3-flow-v1", "flow record"):
            if flow.get("event") == "task.completed" and isinstance(flow.get("worker"), str):
                self.delivered[os.path.realpath(flow["worker"])].add(flow.get("branch"))

    def _checkouts(self, common):
        """Every registered checkout and every state, also of a worktree that is gone."""
        found = {str(common): os.path.dirname(common) if os.path.basename(common) == ".git" else None}
        for folder in discovery.folders(Path(common) / "worktrees", 1):
            try:
                found[str(folder)] = os.path.dirname(discovery.read(folder / "gitdir").decode().strip())
            except discovery.ERRORS:
                found[str(folder)] = None
                self.notes.append(f"{folder}: the worktree of this Git directory is not known")
        for git_dir, worktree in found.items():
            state, is_damaged = None, False
            if os.path.lexists(os.path.join(git_dir, paths.STATE_NAME)):
                try:
                    state = _state(git_dir, worktree)
                    self.states[git_dir] = state
                except discovery.ERRORS:
                    is_damaged = True
                    self.notes.append(f"{os.path.join(git_dir, paths.STATE_NAME)}: the workflow state cannot be read")
            if worktree and os.path.isdir(worktree):
                real = os.path.realpath(worktree)
                self.places[real] = common
                if state is None and not is_damaged and git_dir != str(common) and real not in self.intents:
                    self.notes.append(f"{real}: this worktree has no workflow state")
                self._worktree(real, paths.repository_folder(str(common)), state)

    def _add(self, category, repository, task, path, *notes, **more):
        row = self.rows.get(path)
        if row is None:
            self.rows[path] = {"category": category, "repository": repository, "task": task, "path": path, **more,
                               "notes": [note for note in notes if note]}
        elif (row["repository"], row["task"]) != (repository, task):
            row["notes"].append(f"Also used by {repository} {task}")

    def _worktree(self, path, repository, state):
        intents = self.intents.get(path, [])
        unsettled = next((item for item in intents if not item["settled"]), None)
        settled = [item for item in intents if item["settled"]]
        task = state["taskBranch"] if state else intents[0]["task"] if intents else None
        category, more, proof, notes = None, {}, None, []
        if unsettled:
            category, more = "awaiting_qa", {"cleanup": "unfinished"}
        elif state and state["stage"] != "cleaned-up":
            if state["stage"] == "completed" or state["taskBranch"] in self.delivered.get(path, ()):
                category = "awaiting_qa"
        elif state or settled:
            generation = state and state.get("buildRootId")
            proof = next((item for item in settled if generation and item["stateId"] == generation), None)
            category = "settled_worktree" if proof else "unproven_settlement"
            if not proof:
                more = {"settlement": "unknown"}
                notes = [] if settled else ["No group cleanup is known for this worktree"]
        notes += [f"Cleanup {item['command']} of group {item['group']} is settled, but nothing proves that it belongs "
                  "to the current state" for item in settled if item is not proof]
        if category:
            self._add(category, repository, task, path, *notes, **more)
        else:
            self.notes += [f"{path}: {note}" for note in notes]

    def lost_worktrees(self):
        """Cleanups of folders that no repository lists any more."""
        for path, intents in self.intents.items():
            if path not in self.places and os.path.isdir(path):
                self._worktree(path, intents[0]["repository"], None)

    # ---- child: outputs ----
    def outputs(self):
        live = []
        for git_dir, state in self.states.items():
            repository = paths.repository_folder(state["gitCommonDir"])
            try:
                rows, protected = paths.rows_of(state), paths.protected_folders(state)
                require(all(row["disposition"] in ("active", "retained", "cleaned") for row in rows), "damaged rows")
            except discovery.ERRORS:
                self.notes.append(f"{git_dir}: the registered build outputs cannot be read")
                continue
            for row in rows:
                spelled = os.path.normpath(os.path.join(state["worktreeRoot"], row["path"]))
                path = scan.Reader.resolve(spelled)
                note = ("This is a symlink, and its target is not measured" if os.path.islink(path) else
                        "This is a shared or protected folder and is not measured"
                        if paths.is_protected(path, state, protected) else None)
                if row["disposition"] != "cleaned" and not paths.is_protected(os.path.realpath(path), state, protected):
                    live += [path, os.path.realpath(path)]
                if not os.path.lexists(path):
                    continue
                if row["disposition"] == "cleaned":
                    self._add("orphan_output", repository, state["taskBranch"], path,
                              "It is registered as cleaned, but it exists", note, **({"skip": True} if note else {}))
                else:
                    self._add(f"{row['disposition']}_output", repository, state["taskBranch"], path, note,
                              **({"skip": True} if note else {}))
        self._roots(Tree(live))

    def _roots(self, live):
        owners = {}
        for git_dir, state in self.states.items():
            try:
                owners[paths.managed_root(state)] = git_dir, state
            except discovery.ERRORS:
                self.notes.append(f"{git_dir}: the ID of the build root is damaged")
        if os.path.realpath(paths.base()) != paths.base():
            self.notes.append(f"{paths.base()}: this folder is behind a symlink and is not examined")
            return
        for folder, marker in discovery.markers():
            root = str(folder)
            try:
                require(marker is not None and marker["buildRootId"] == folder.name, "foreign marker")
                task = marker["taskBranch"]
                if root in owners:
                    git_dir, state = owners[root]
                    require(paths.root_status(state, git_dir)[1] == paths.PROVEN, "foreign marker")
                children = [path for path in scan.Reader.children(root) if os.path.basename(path) != paths.MARKER]
            except discovery.ERRORS:
                self.notes.append(f"{root}: this folder has no valid marker, so its content is not examined")
                continue
            if live.covers(root) or not children:
                continue
            repository = folder.parent.name
            if root not in owners and not live.touches(root):
                self._add("orphan_output", repository, task, root, "No current task uses this build root")
                continue
            for path in children:
                if not live.covers(path):
                    self._add("orphan_output", repository, task, path, "No registered output explains this content")


def _common_at(cwd, only=False):
    """The common Git directory of a folder. With `only`, the folder itself must be the root of a checkout."""
    for folder in (Path(cwd),) if only else (Path(cwd), *Path(cwd).parents):
        if os.path.lexists(folder / ".git"):
            try:
                return discovery.common_of(discovery.git_dir_of(folder))
            except discovery.ERRORS:
                return None
    return None


def _state(git_dir, worktree):
    state = decode(discovery.read(os.path.join(git_dir, paths.STATE_NAME)))
    require(all(isinstance(state[key], str) and state[key] for key in ("stage", "taskBranch", "worktreeRoot", "gitCommonDir")),
            "damaged state")
    require(worktree is None or os.path.realpath(state["worktreeRoot"]) == os.path.realpath(worktree),
            "the state belongs to another worktree")
    return state


def survey(cwd):
    found = _Survey(cwd)
    found.lost_worktrees()
    found.outputs()
    return {"rows": list(found.rows.values()), "notes": found.notes}


# ---- parent ----
def _time(seconds):
    return None if seconds is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _external(scanner, system_root, until):
    names = [os.path.join(paths.home(), name) for name in _HOME_FOLDERS]
    names += [os.path.join(system_root, name) for name in _SYSTEM_FOLDERS]
    rows, notes_of_links = [], []
    for path, found in zip(names, scanner.ask([{"op": "entries", "path": path} for path in names], until)):
        if found is None:
            found = {"count": None, "oldest": None, "newest": None}
            notes = ["This folder could not be read"]
        elif not found["exists"]:
            if found.get("link"):
                notes_of_links.append(f"{path}: this is a symlink, and its target is not measured")
            continue
        else:
            notes = []
        rows.append({"category": EXTERNAL, "repository": None, "task": None, "path": path,
                     "entryCount": found["count"], "oldestModifiedAt": _time(found["oldest"]),
                     "newestModifiedAt": _time(found["newest"]), "notes": notes})
    return rows, notes_of_links


def _measure(scanner, rows, inner):
    """Fill in the sizes. The deepest paths come first, so a shared file counts for the most specific row.

    This order mixes the categories. Each has an equal part of the time, and a row can use only what the parts of the
    other waiting categories leave.
    """
    rows = sorted(rows, key=lambda row: (row["category"] == EXTERNAL, -row["path"].count("/"), row["path"]))
    waiting, spent = Counter(row["category"] for row in rows), Counter()
    part = (scanner.deadline - time.monotonic()) / max(1, len(waiting))
    for row in rows:
        started, category = time.monotonic(), row["category"]
        waiting[category] -= 1
        reserved = sum(max(0, part - spent[name]) for name, count in waiting.items() if count and name != category)
        size = None
        if not row.pop("skip", False):
            request = {"op": "measure", "path": row["path"], "exclude": inner[row["path"]], "shared": True}
            size = scanner.ask([request], scanner.deadline - reserved)[0]
        row.update(size or _NO_SIZE)
        spent[category] += time.monotonic() - started


def _containment(rows):
    """(rows inside each path, the nearest containing row of each contained path)."""
    known, inner, overlaps = {row["path"] for row in rows}, defaultdict(list), []
    for path in sorted(known):
        outer = [parent for parent in parents(path) if parent in known]
        for parent in outer:
            inner[parent].append(path)
        if outer:
            overlaps.append({"path": path, "inside": outer[0]})
    return inner, overlaps


def run(cwd, system_root="/"):
    with scan.Scanner() as scanner:
        found = scanner.one("survey", cwd=cwd)
        notes = found["notes"] if found else ["The search for tasks did not finish, so their worktrees and outputs are missing"]
        rows = found["rows"] if found else []
        # The external folders are only listed here, because they can contain registered outputs.
        now = time.monotonic()
        until = now + (scanner.deadline - now) / (len({row["category"] for row in rows}) + 1)
        external, links = _external(scanner, os.path.abspath(system_root), until)
        rows += external
        notes += links
        inner, overlaps = _containment(rows)
        _measure(scanner, rows, inner)
    partial = found is None or not all(row["complete"] for row in rows)
    if any(not row["complete"] for row in external):
        notes.append("An external folder exceeded its limit or could not be read. Its size is a lower bound")
    rows.sort(key=lambda row: (CATEGORIES.index(row["category"]), -row["allocatedBytes"], row["path"]))
    return {"version": 1, "complete": not partial,
            "limits": {"totalSeconds": scan.TOTAL_SECONDS, "perRootSeconds": scan.ROOT_SECONDS,
                       "maxEntries": scan.MAX_ENTRIES},
            "totals": {"allocatedBytes": sum(row["allocatedBytes"] for row in rows if row["category"] != EXTERNAL),
                       "externalBytes": sum(row["allocatedBytes"] for row in external), "partial": partial},
            "rows": rows, "overlaps": overlaps, "notes": notes}
