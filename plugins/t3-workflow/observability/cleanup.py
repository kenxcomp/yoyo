"""Preview and remove test observations of the invocation-error fixture, or projects that the operator names.

The scan is read-only and takes no lock. Every path is opened relative to a checked directory descriptor, so a
replaced path cannot redirect a check or a deletion.

With `apply` one task is the unit and its exclusive lock protects the decision. The rename into `.cleanup` is the
only commit point: before it nothing has changed, and after it the entry names all that is still to do and exists
until that is done. A later run finishes the entries of an interrupted one.
"""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import fcntl
import os
from pathlib import Path
import re
import secrets
import stat
from subprocess import SubprocessError
import time

from communication.state import project_key
from . import store
from .insights import DAY, IDENTIFIER
from .scope import Refusal

CLEANUP = ".cleanup"
ENTRY = re.compile(r"([a-f0-9]{64})\.([a-f0-9]{64})\.([0-9]+)\.[a-f0-9]+")
# The literal thread IDs of tests/test_invocation_error.py.
FIXTURE = (store.digest("t-coord"), store.digest("t-worker"))
MAX_ROWS = 11
# The first reason that applies is reported. A named project waives the conditions in WAIVABLE.
REASONS = ("unsafe-path", "unknown-entry", "pending", "malformed", "empty", "conflict", "protected",
           "signature-mismatch", "not-idle")
WAIVABLE = {"conflict": "content-signature", "signature-mismatch": "content-signature", "protected": "known-repository"}
PREREQUISITE = ("Before --apply, stop every session and every store command of a version without the directory check, "
                "including clear, prune and reports. The store cannot detect them. --apply confirms this.")
LIMITS = ("A candidate matches the test fixture in every detail. That is strong evidence and not a proof of origin. "
          "Protect a repository with --protect-repo. A deletion with --apply is final.")


class Unsafe(OSError):
    """A path with a link, a foreign owner, a wrong mode or another filesystem."""


@contextmanager
def opened(name, parent=None, device=None):
    """Open one private directory without following a link."""
    try:
        handle = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise Unsafe("unsafe directory") from exc
    try:
        info = os.fstat(handle)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or device not in (None, info.st_dev):
            raise Unsafe("unsafe directory")
        yield handle
    finally:
        os.close(handle)


def listing(handle):
    """The metadata of each entry by name, without its content."""
    return {name: os.stat(name, dir_fd=handle, follow_symlinks=False) for name in os.listdir(handle)}


def snapshot(infos):
    """All that the scan judges about the entries, and what shows new content. The locked comparison uses it too."""
    return {name: (info.st_ino, info.st_mode, info.st_uid, info.st_nlink, info.st_size, info.st_mtime_ns)
            for name, info in infos.items()}


@dataclass
class Project:
    name: str
    flaws: set = field(default_factory=set)
    tasks: dict = field(default_factory=dict)  # (coordinator, task): (inode, snapshot)
    rows: list = field(default_factory=list)
    newest_ms: int = 0

    def touched(self, milliseconds):
        self.newest_ms = max(self.newest_ms, milliseconds)

    def matches_fixture(self):
        events = [row["data"] for row in self.rows if row["kind"] == "quality"]
        return (list(self.tasks) == [FIXTURE] and len(events) == len(self.rows) <= MAX_ROWS
                and all(e["kind"] == "test" and e.get("stage") == 2 for e in events)
                and any(e["outcome"] == "diagnosed" and e.get("failure_cause") == "invocation-error" for e in events)
                and any(e["outcome"] == "failed" for e in events))

    def counts(self):
        return dict(Counter("quality/" + row["data"]["kind"] if row["kind"] == "quality" else row["kind"]
                            for row in self.rows))


def _row(handle, name, inode, scope):
    file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=handle)
    try:
        info = os.fstat(file)
        if info.st_ino != inode or not stat.S_ISREG(info.st_mode) or info.st_size > store.MAX_ROW:
            raise ValueError("changed or oversized record")
        return store.check_row(store.decode(os.read(file, store.MAX_ROW + 1)), scope, name.partition(".")[0])
    finally:
        os.close(file)


def _file_flaw(name, info, pending):
    """Judge one entry of a task directory by its name and metadata."""
    if stat.S_ISLNK(info.st_mode):
        return "unsafe-path"
    if not stat.S_ISREG(info.st_mode):
        return "unknown-entry"
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        return "unsafe-path"
    if info.st_nlink != 1:
        # A writer that stopped between link and unlink leaves both names of one file.
        return "pending" if info.st_nlink == 2 and info.st_ino in pending else "unsafe-path"
    if name.endswith(".pending"):
        return "pending"
    stem, _, kind = name.partition(".")
    return None if IDENTIFIER.fullmatch(stem) and kind in ("json", "replay", "conflict") else "unknown-entry"


def _scan_task(handle, scope, project):
    infos = listing(handle)
    pending = {info.st_ino for name, info in infos.items() if name.endswith(".pending")}
    originals, audits = {}, []
    for name, info in infos.items():
        project.touched(-(-info.st_mtime_ns // 1_000_000))
        flaw = _file_flaw(name, info, pending)
        if flaw:
            project.flaws.add(flaw)
            continue
        stem, _, kind = name.partition(".")
        try:
            row = _row(handle, name, info.st_ino, scope)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            project.flaws.add("malformed")
            continue
        project.touched(row["timestamp_ms"])
        if kind == "json":
            originals[stem] = row
        else:
            audits.append((stem, kind, row))
    for stem, kind, row in audits:
        if kind == "conflict":
            project.flaws.add("conflict")
        if stem not in originals or (
                kind == "replay" and dict(row, timestamp_ms=originals[stem]["timestamp_ms"]) != originals[stem]):
            project.flaws.add("malformed")
    if not originals:
        project.flaws.add("empty")
    project.rows.extend(originals.values())
    project.tasks[scope[1:]] = (os.fstat(handle).st_ino, snapshot(infos))


def _children(handle, device, project):
    """Yield (name, descriptor) for each digest directory and note everything else as a flaw."""
    names = sorted(os.listdir(handle))
    if not names:
        project.flaws.add("empty")
    for name in names:
        info = os.stat(name, dir_fd=handle, follow_symlinks=False)
        if not IDENTIFIER.fullmatch(name) and not stat.S_ISLNK(info.st_mode):
            project.flaws.add("unknown-entry")
            continue
        try:
            with opened(name, handle, device) as child:
                yield name, child
        except Unsafe:
            project.flaws.add("unsafe-path")


def scan(root, device, name):
    """Examine one project directory completely. A missing one raises FileNotFoundError."""
    project = Project(name)
    try:
        with opened(name, root, device) as handle:
            try:
                for coordinator, owner in _children(handle, device, project):
                    for task, folder in _children(owner, device, project):
                        _scan_task(folder, (name, coordinator, task), project)
            except FileNotFoundError:
                # Something disappeared during the scan, so the project is in use.
                project.flaws.add("not-idle")
    except Unsafe:
        project.flaws.add("unsafe-path")
    return project


def settings_keys(file, version, projects, *layers):
    """Project keys of one settings file. A missing file has none, and an untrusted one raises."""
    path = Path.home() / ".config/t3-workflow" / file
    if path.parent.is_symlink():
        raise ValueError("unsafe settings path")
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return set()
    with os.fdopen(handle, "rb") as source:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("unsafe settings file")
        data = store.decode(source.read())
    if (not isinstance(data, dict) or data.get(version) != 1
            or not all(isinstance(data.get(layer), dict) for layer in (projects, *layers))
            or not all(IDENTIFIER.fullmatch(key) for key in data[projects])):
        raise ValueError("invalid settings file")
    return set(data[projects])


def protection(repo, protect):
    """Return (all protected digests, those of --protect-repo, whether every source was readable)."""
    explicit, known, complete = set(), set(), True
    for source, target in [(repo, known), *((path, explicit) for path in protect)]:
        try:
            target.add(store.digest(project_key(source.expanduser().resolve(strict=True))))
        except (OSError, ValueError, RuntimeError, SubprocessError):
            complete = False
    for source in (("strategy.json", "v", "project", "global_layer", "thread", "task"),
                   ("model-settings.json", "version", "projects", "global", "threads", "tasks")):
        try:
            known.update(map(store.digest, settings_keys(*source)))
        except (OSError, ValueError, TypeError, RecursionError):
            complete = False
    return known | explicit, explicit, complete


def judge(project, protected, now, *, named):
    """Return (reason to keep it or None, waived conditions)."""
    flaws = set(project.flaws)
    if project.name in protected:
        flaws.add("protected")
    if not project.matches_fixture():
        flaws.add("signature-mismatch")
    if project.newest_ms > now - DAY:
        flaws.add("not-idle")
    waived = {WAIVABLE[flaw] for flaw in flaws & WAIVABLE.keys()} if named else set()
    if named:
        flaws -= WAIVABLE.keys()
    return next((reason for reason in REASONS if reason in flaws), None), sorted(waived)


def _names(parent, name, handle):
    """Whether this path still names the open directory."""
    return os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(handle))


def _unchanged(root, device, project, scope, handles):
    """Compare a locked task with the scan. No file is read, so a live task is locked only for a moment."""
    top, owner, handle = handles
    coordinator, task = scope
    inode, noted = project.tasks[scope]
    if not (_names(root, project.name, top) and _names(top, coordinator, owner) and _names(owner, task, handle)):
        return False
    if os.fstat(handle).st_ino != inode or snapshot(listing(handle)) != noted:
        return False
    # Tasks that this run has already removed are missing. Anything new shows that the project is in use.
    coordinators = {known for known, _ in project.tasks}
    for name in os.listdir(top):
        if name not in coordinators:
            return False
        with opened(name, top, device) as folder:
            if not {(name, child) for child in os.listdir(folder)} <= project.tasks.keys():
                return False
    return True


def _remove_empty(name, parent):
    try:
        os.rmdir(name, dir_fd=parent)
    except OSError as exc:
        # New content keeps a parent alive. A missing one is done.
        if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
            raise


def _erase(root, folder, device, entry, handle):
    """Do all that the entry stands for. The caller holds its lock and has checked its inode and its files."""
    for name in os.listdir(handle):
        os.unlink(name, dir_fd=handle)
    project, coordinator = ENTRY.fullmatch(entry).group(1, 2)
    try:
        with opened(project, root, device) as top:
            _remove_empty(coordinator, top)
    except FileNotFoundError:
        pass
    _remove_empty(project, root)
    os.rmdir(entry, dir_fd=folder)


def _remove(root, folder, device, project, scope):
    """Remove one task of a candidate. Return removed, left (in `.cleanup`) or the reason to keep it."""
    coordinator, task = scope
    moved = False
    try:
        with (opened(project.name, root, device) as top, opened(coordinator, top, device) as owner,
              opened(task, owner, device) as handle):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not _unchanged(root, device, project, scope, (top, owner, handle)):
                return "changed"
            entry = f"{project.name}.{coordinator}.{os.fstat(handle).st_ino}.{secrets.token_hex(8)}"
            os.rename(task, entry, src_dir_fd=owner, dst_dir_fd=folder)
            moved = True
            if not _names(folder, entry, handle):
                return "left"
            _erase(root, folder, device, entry, handle)
            return "removed"
    except OSError as exc:
        if moved:
            return "left"
        if isinstance(exc, BlockingIOError):
            return "busy"
        return "changed" if isinstance(exc, FileNotFoundError) else "unsafe-path"


def _entry_reason(folder, device, name, *, lock, erase=None):
    """Why an entry is still there, or None after `erase`. A missing one raises FileNotFoundError."""
    match = ENTRY.fullmatch(name)
    if not match:
        return "unsafe-path"
    try:
        with opened(name, folder, device) as handle:
            if lock:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not _names(folder, name, handle) or os.fstat(handle).st_ino != int(match[3]):
                return "inode-mismatch"
            if not all(stat.S_ISREG(os.stat(child, dir_fd=handle, follow_symlinks=False).st_mode)
                       for child in os.listdir(handle)):
                return "unsafe-path"
            if erase:
                erase(name, handle)
                return None
            return "interrupted"
    except FileNotFoundError:
        raise
    except BlockingIOError:
        return "busy"
    except Unsafe:
        return "unsafe-path"
    except OSError:
        return "interrupted"


def leftovers(root, device, *, lock=False, finish=False):
    """Examine the entries of `.cleanup` as (name, reason). With `finish` complete those that can be completed.

    A preview takes no lock, so it reports the entry of a running cleanup as interrupted.
    """
    found = []
    try:
        with opened(CLEANUP, root, device) as folder:
            def finisher(entry, handle):
                _erase(root, folder, device, entry, handle)

            erase = finisher if finish else None
            for name in sorted(os.listdir(folder)):
                try:
                    found.append((name, _entry_reason(folder, device, name, lock=lock, erase=erase)))
                except FileNotFoundError:
                    pass  # Another run has finished it.
    except FileNotFoundError:
        pass
    except Unsafe:
        return [(CLEANUP, "unsafe-path")]
    return found


def _apply(root, device, project, result):
    try:
        os.mkdir(CLEANUP, 0o700, dir_fd=root)
    except FileExistsError:
        pass
    try:
        with opened(CLEANUP, root, device) as folder:
            for scope in project.tasks:
                outcome = _remove(root, folder, device, project, scope)
                if outcome == "removed":
                    result["counts"]["removed"] += 1
                elif outcome != "left":
                    result["kept"].append(dict(project=project.name, task=scope[1], reason=outcome))
    except Unsafe:
        pass  # Nothing more is removed, and the last look at the entries reports the folder.


def run(repo, *, protect=(), named=(), apply=False, now=None):
    """Return the report of one run. Without `apply` nothing changes."""
    now = time.time_ns() // 1_000_000 if now is None else now
    protected, explicit, complete = protection(repo, protect)
    if explicit & set(named):
        raise Refusal("protected-project", "a named project belongs to a repository of --protect-repo")
    if apply and not complete:
        raise Refusal("protection-unavailable", "a repository or a settings file cannot be read and checked")
    result = dict(applied=apply, protection_complete=complete, prerequisite=PREREQUISITE, limits=LIMITS,
                  candidates=[], kept=[], leftovers=[], counts=dict(removed=0, finished=0, kept=0, remaining=0))
    try:
        with opened(Path.home() / store.STORE) as root:
            device = os.fstat(root).st_dev
            # Finish earlier entries first. Their empty parents would otherwise look like a damaged project.
            earlier = leftovers(root, device, lock=True, finish=True) if apply else []
            result["counts"]["finished"] = sum(reason is None for _, reason in earlier)
            usable = apply and (CLEANUP, "unsafe-path") not in earlier
            for name in dict.fromkeys(named) if named else sorted(filter(IDENTIFIER.fullmatch, os.listdir(root))):
                try:
                    project = scan(root, device, name)
                except FileNotFoundError:
                    if named:
                        result["kept"].append(dict(project=name, reason="missing"))
                    continue
                reason, waived = judge(project, protected, now, named=bool(named))
                if reason:
                    result["kept"].append(dict(project=name, reason=reason))
                    continue
                result["candidates"].append(dict(project=name, basis="named" if named else "signature",
                                                 tasks=len(project.tasks), rows=project.counts(), waived=waived))
                if usable:
                    _apply(root, device, project, result)
            result["leftovers"] = [dict(entry=name, reason=reason)
                                   for name, reason in leftovers(root, device, lock=apply)]
    except FileNotFoundError:
        result["kept"] = [dict(project=name, reason="missing") for name in dict.fromkeys(named)]
    except Unsafe as exc:
        if not named:
            raise Refusal("storage-unavailable", "the observation store is unsafe") from exc
        result["kept"] = [dict(project=name, reason="unsafe-path") for name in dict.fromkeys(named)]
    result["counts"].update(kept=len(result["kept"]), remaining=len(result["leftovers"]))
    return result
