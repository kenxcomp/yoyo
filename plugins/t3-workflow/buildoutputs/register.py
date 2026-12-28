"""Find the task of a build and record its outputs in the state of that task, within a fixed time."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from communication.contracts import ROOT, decode, encode, require
from communication.group_store import LOCAL_MODES, normalize_worktree_path, scan_groups, state_lock
from communication.state import common, git
from retirement import ledger

from . import discovery, paths

STATE_SCRIPT = ROOT / "scripts/t3-workflow-state.sh"
HOOK_SECONDS, HOOK_LOCK_SECONDS = 2, 0.5
COMMAND_SECONDS, COMMAND_LOCK_SECONDS = 30, 5
_CLEANUP_MARK = "t3-build-cleanup.json"


# ---- the task ----
def mark_cleanup(worktree):
    """Record at a worktree of this machine that its cleanup has started. The state script reads it at each commit.

    The mark names one generation of the state, so it never closes a later task in the same checkout.
    """
    git_dir = _git_dir(worktree)
    require((git_dir / paths.STATE_NAME).is_file(), "the worktree has no workflow state")
    with state_lock(git_dir):
        state = decode(discovery.read(git_dir / paths.STATE_NAME))
        (git_dir / _CLEANUP_MARK).write_text(encode(_generation(state)))


def _generation(state):
    return {"version": 1, "createdAt": state["createdAt"], "buildRootId": state.get("buildRootId")}


def _is_marked(git_dir, state):
    """Whether the cleanup of this generation has started. An unreadable mark raises."""
    mark = git_dir / _CLEANUP_MARK
    return os.path.lexists(mark) and decode(discovery.read(mark)) == _generation(state)


def _is_of_earlier_task(intent, state):
    """Whether a stored cleanup belongs to an earlier task in this checkout. Without a proof it counts for this one."""
    settled_id = (intent.get("buildOutputCheck") or {}).get("stateId")
    if settled_id:
        return settled_id != state.get("buildRootId")
    # Both times come from this machine. If its clock was set back, the mark still shows the cleanup of this task.
    return bool(intent.get("frozenAt")) and intent["frozenAt"] < state["createdAt"]


def _cleanup_started(shared, worktree, git_dir, state):
    """Whether a cleanup of this task or a confirmed retirement exists. An unreadable record raises."""
    for group in scan_groups(worktree):
        for task in (group.get("tasks") or {}).values():
            intent = task.get("cleanupIntent")
            # The same path on a linked machine is another worktree.
            if (intent and intent["transportMode"] in LOCAL_MODES
                    and normalize_worktree_path(intent["expectedWorktree"]) == worktree
                    and not _is_of_earlier_task(intent, state)):
                return True
    if _is_marked(git_dir, state):
        return True
    for path in sorted((shared / ledger.DIRECTORY).glob("*.json")):
        if ledger.is_active(ledger.load(shared, decode(path.read_bytes())["thread"])):
            return True
    return False


def _completed_host(cwd):
    top = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve(strict=True)
    git_dir = Path(git(top, "rev-parse", "--absolute-git-dir")).resolve(strict=True)
    path = git_dir / paths.STATE_NAME
    if path.is_symlink() or not path.is_file():
        return None
    state = decode(path.read_bytes())
    if (state["stage"] != "completed" or os.path.realpath(state["worktreeRoot"]) != str(top)
            or state["taskBranch"] != git(top, "branch", "--show-current")):
        return None
    shared = common(top)
    if _cleanup_started(shared, str(top), git_dir, state):
        return None
    return {"role": "host", "stateFile": path, "state": state,
            "info": {"worktreeRoot": top, "gitDir": git_dir, "gitCommonDir": shared}}


def output_context(context, cwd):
    """The task that owns the builds in `cwd`: the given result of `discover_context`, or a host that is completed
    and has no cleanup yet. None if there is no such task, or if a record cannot be read."""
    if context is not None:
        return context
    try:
        return _completed_host(cwd)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        return None


def delegate_of(context):
    """The checkout of a delegate, or None in the host worktree."""
    return None if context["role"] == "host" else str(context["info"]["worktreeRoot"])


# ---- writes ----
def _git_dir(worktree):
    """The Git directory of a checkout, without a Git process."""
    pointer = Path(worktree) / ".git"
    if pointer.is_dir():
        return pointer.resolve()
    text = pointer.read_text().strip()
    require(text.startswith("gitdir: "), "invalid Git pointer")
    return (Path(worktree) / text[len("gitdir: "):]).resolve()


class Writer:
    """Calls of the state script for one task. All of them together end within `seconds`."""

    def __init__(self, context, seconds, lock_seconds):
        self.state = context["state"]
        self.host = self.state["worktreeRoot"]
        self.git_dir = Path(context["stateFile"]).parent.resolve()
        self.deadline = time.monotonic() + seconds
        self.lock_seconds = lock_seconds

    def _run(self, *args):
        require(_git_dir(self.host) == self.git_dir, "the worktree has another workflow state")
        env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "T3_WF_"))}
        env["T3_WF_LOCK_WAIT_MS"] = str(int(self.lock_seconds * 1000))
        proc = subprocess.Popen(["bash", str(STATE_SCRIPT), *args], cwd=self.host, env=env, text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
        try:
            out, err = proc.communicate(timeout=max(0.01, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise ValueError("the workflow state could not be written in time") from None
        finally:
            if proc.returncode is None:
                os.killpg(proc.pid, signal.SIGKILL)
                try:
                    proc.communicate(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass  # The system cannot end the process now. Waiting would hold the command.
        require(proc.returncode == 0, (err.strip().splitlines() or ["the workflow state was not written"])[-1])
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def _expected(self):
        return ("--expect-created-at", self.state["createdAt"],
                "--expect-build-root-id", self.state.get("buildRootId", "none"))

    def _new_id(self, *args):
        answer = self._run("ensure-build-root-id", *self._expected(), *args)
        self.state = {**self.state, "buildRootId": answer["BUILD_ROOT_ID"]}

    @contextmanager
    def before_cleanup(self):
        """Hold the state lock for a step that must not follow the start of a cleanup."""
        with state_lock(self.git_dir, max(0, min(self.lock_seconds, self.deadline - time.monotonic()))):
            require(not _is_marked(self.git_dir, self.state), "the cleanup of this worktree has started")
            yield

    def root(self):
        """The managed root with its marker. The ID is stored first, so no root exists without its task."""
        if "buildRootId" not in self.state:
            self._new_id()
        with self.before_cleanup():
            return paths.create_root(self.state, self.git_dir)

    def renew(self):
        root = paths.managed_root(self.state)
        self._new_id(*(("--retire", root) if root else ()))

    def add(self, path, kind, key=None, cache=False):
        """Add a row for a canonical path that is not registered yet. Another process can have been faster, so only
        the state afterwards tells which row it is."""
        record = {"path": path, "kind": kind, "disposition": "active"}
        if cache:
            record["class"] = "cache"
        if key:
            record["platform"], record["role"] = key
        self._run("upsert-build-output", "--json", json.dumps(record), "--if-absent", *self._expected())
        self.refresh()

    def refresh(self):
        """Read what is committed now."""
        state = decode(discovery.read(self.git_dir / paths.STATE_NAME))
        require(_generation(state) == _generation(self.state), "the workflow state has a new task or build root now. Repeat the command")
        self.state = state

    def change(self, row, **values):
        """Add or change a row by the rules of a manual call."""
        record = {name: row[name] for name in ("path", "kind", "disposition")}
        self._run("upsert-build-output", "--json", json.dumps({**record, **values}), *self._expected())


# ---- folders ----
def _rows_at(state, path):
    """All rows of a canonical path. A state of an older version can have several."""
    return [row for row in paths.rows_of(state) if paths.canonical(row["path"], state["worktreeRoot"]) == path]


def _touches_evidence(state, folder):
    """Whether a folder is, contains or lies in evidence. Evidence that is gone counts only at its own path."""
    path = paths.canonical(folder)
    for row in paths.rows_of(state):
        if row.get("class") == "evidence":
            place = paths.canonical(row["path"], state["worktreeRoot"])
            is_gone = row["disposition"] == "cleaned"
            if place == path or not is_gone and (paths.inside(place, path) or paths.inside(path, place)):
                return True
    return False


def _leads_out(state, folder):
    """Whether a folder lies in another managed root, by its spelling or its target, or leaves this one by a symlink."""
    root, spelled, path = paths.managed_root(state), os.path.normpath(folder), paths.canonical(folder)
    if root and paths.inside(spelled, root):
        return not paths.inside(path, os.path.realpath(root))
    return paths.is_foreign(spelled, root) or paths.is_foreign(path, root)


def reusable_folder(state, key):
    """The registered folder of a key that a cache can use, or None."""
    folder = paths.registered_folder(state, key)
    return None if folder and (_touches_evidence(state, folder) or _leads_out(state, folder)) else folder


def _refuse_evidence(state, folder, klass):
    require(klass == "evidence" or not _touches_evidence(state, folder),
            f"{folder} holds evidence or lies in it. Use another --role, or --renew, to get a folder for a cache")


def folder_for(state, key, klass=None):
    """The folder for a key, or None while the state has no managed root. It raises if the folder cannot be used."""
    root = paths.managed_root(state)
    folder = None if klass == "evidence" else reusable_folder(state, key)
    folder = folder or root and paths.key_folder(root, key)
    if folder:
        _refuse_evidence(state, folder, klass)
        require(not _leads_out(state, folder), f"{folder} leads out of the managed build root")
    return folder


def build_root(context, platform, role, *, kind=None, klass=None, renew=False):
    """(path, warning or None) of the registered folder for one kind of build. Without a warning it exists."""
    for name, value in (("platform", platform), ("role", role)):
        require(paths.SLUG.fullmatch(value), f"--{name} must match {paths.SLUG.pattern}")
    writer = Writer(context, COMMAND_SECONDS, COMMAND_LOCK_SECONDS)
    key = paths.output_key(platform, role, delegate_of(context))
    if renew:
        writer.renew()
    else:
        folder_for(writer.state, key, klass)    # It refuses before anything is created.
    writer.root()
    folder = folder_for(writer.state, key, klass)
    path = paths.canonical(folder)
    _reserve(writer, path, key, kind, klass)
    with writer.before_cleanup():   # A registered folder needs no new row, so the state script has not checked this.
        writer.refresh()
        if _row_of(writer.state, path)["disposition"] == "active":
            try:
                os.makedirs(path, exist_ok=True)
            except OSError as exc:      # For example in a sandbox that allows writes only in the worktree.
                raise ValueError(f"cannot create {folder}: {exc.strerror}") from exc
    # Another process can have registered evidence or finished the folder in the meantime.
    writer.refresh()
    _refuse_evidence(writer.state, folder, klass)
    disposition = _row_of(writer.state, path)["disposition"]
    if disposition == "active":
        return folder, None
    return folder, (f"{folder} is registered as {disposition}. Before you build into it, run upsert-build-output with the "
                    "disposition active and --reopen.")


def _row_of(state, path):
    """The row that counts for a path, or None."""
    rows = _rows_at(state, path)
    return next((row for row in rows if row["disposition"] == "active"), rows[0] if rows else None)


def _reserve(writer, path, key, kind, klass):
    """Register a folder, or change its row. A finished row stays finished."""
    row = _row_of(writer.state, path)
    if row is None and klass == "evidence":
        writer.change({"path": path, "kind": kind or "derived-data", "disposition": "active"}, platform=key[0],
                      role=key[1], **{"class": klass})
    elif row is None:
        writer.add(path, kind or "derived-data", key, cache=True)
    else:
        changes = {name: value for name, value in (("kind", kind), ("class", klass)) if value and row.get(name) != value}
        if changes:
            writer.change(row, **changes)
