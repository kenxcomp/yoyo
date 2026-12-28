"""The files of retry candidates and of the checkout, as the retry store captures them (contract, section 9.4).

Every function only reads. The index, the objects and the references of the repository stay as they are."""
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from communication.contracts import require
from retirement import gitfacts
from retry import snapshots

TEXT_LIMIT = 1024 * 1024
CHANGES = {"A": "added", "M": "modified", "D": "deleted", "T": "type_changed"}
DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none", "--raw", "--numstat",
        "--no-abbrev", "-z")
# A file monitor or a split index would write into the Git directory, even for a private index.
PRIVATE = ("-c", "core.fsmonitor=false", "-c", "core.splitIndex=false")
# With these settings Git ignores the skip-worktree mark of every file that is on disk.
PRESENT = ("-c", "core.sparseCheckout=true", "-c", "sparse.expectFilesOutsideOfPatterns=false")
# Settings that change what the owner captures from the same files.
CAPTURE = r"^(core\.(attributesfile|autocrlf|eol|filemode|symlinks|worktree)|attr\.tree|filter\..*)$"


# ---- the index of the owner ----
def _head(cwd):
    """(commit, branch), each None if there is none. A damaged HEAD raises, because Git refuses to resolve its name."""
    name = gitfacts.git(cwd, "symbolic-ref", "-q", "HEAD", ok=(0, 1))[1].strip()
    # A branch without a commit has a name and no object.
    commit = gitfacts.git(cwd, "rev-parse", "-q", "--verify", "HEAD", ok=(0, 1) if name else (0,))[1].strip()
    return commit or None, name.removeprefix("refs/heads/") or None


@contextmanager
def _private(cwd, entries="", form=("--index-info",), config=PRIVATE):
    """The environment of the owner's private index, with more `entries` in this `form` of `update-index`."""
    with tempfile.TemporaryDirectory(prefix="t3-bridge-idx-") as folder:
        try:
            env = snapshots.private_index(cwd, _head(cwd)[0], folder, config=config)
            if entries:
                snapshots._git_bytes(cwd, *PRIVATE, "-c", "core.ignoreStat=false", "update-index", "-z", *form,
                                     extra_env=env, input_bytes=os.fsencode(entries))
        except (RuntimeError, subprocess.TimeoutExpired):
            raise gitfacts.GitError("the index cannot be read") from None
        yield env


@contextmanager
def _index(cwd):
    """The environment in which Git sees every edit that the owner captures.

    A copy is made only if the index hides an edit behind an assume-unchanged mark, or may be missing."""
    marks = {row[:2] for row in gitfacts.git(cwd, "ls-files", "-v", "-z")[1].split("\0")}
    if marks != {""} and "h " not in marks:
        yield None
    else:
        with _private(cwd) as env:
            yield env


# ---- changes ----
def _lines(path):
    """The lines that Git would count for a new file, or None for a binary, special or very large one."""
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return 1
        if not stat.S_ISREG(info.st_mode) or info.st_size > TEXT_LIMIT:
            return None
        data = Path(path).read_bytes()
    except OSError:
        return None
    return None if b"\0" in data[:8000] else data.count(b"\n") + bool(data and not data.endswith(b"\n"))


def _diff(cwd, revisions, env=None):
    """{path: row} of what Git compares. `base` is the mode and object of the first revision."""
    fields, rows = gitfacts.git(cwd, *DIFF, *revisions, "--", env=env)[1].split("\0"), {}
    while fields:
        field = fields.pop(0)
        if field.startswith(":"):
            before, after, old, _new, letter = field[1:].split(" ")
            path = fields.pop(0)
            rows[path] = {"path": path, "change": CHANGES.get(letter[0], "unknown"), "added": None, "removed": None,
                          "base": f"{before} {old}", "link": "160000" in (before, after)}
        elif field:
            added, removed, path = field.split("\t", 2)
            if added != "-" and not rows[path]["link"]:
                rows[path].update(added=int(added), removed=int(removed))
    return rows


def changes(cwd, *revisions):
    """[{path, change, added, removed}] between two commits, or between one commit and the files on disk."""
    if len(revisions) == 2:
        rows = _diff(cwd, revisions)
    else:
        with _index(cwd) as env:
            rows = _diff(cwd, revisions, env)
            new = [name for name in gitfacts.git(cwd, "ls-files", "--others", "--exclude-standard", "-z", env=env)[1]
                   .split("\0") if name]
        known = {path: rows[path]["base"] for path in new if path in rows}
        if known:
            # The commit has these files and the index does not, so Git compares them only after they are added to it.
            with _private(cwd, "".join(f"{base}\t{path}\0" for path, base in known.items())) as env:
                rows = _diff(cwd, revisions, env)
        for path in new:
            if path not in known:
                count = _lines(os.path.join(cwd, path))
                rows[path] = {"path": path, "change": "added", "added": count, "removed": None if count is None else 0}
    return [{name: row[name] for name in ("path", "change", "added", "removed")} for _path, row in sorted(rows.items())]


def live(path, base):
    """The changes of a candidate on disk against `base`, only while its folder is its own worktree."""
    try:
        top = snapshots.repo_paths(path)[0]
    except (RuntimeError, subprocess.TimeoutExpired):
        top = None
    require(top == Path(path).resolve(), "the candidate has no worktree of its own")
    return changes(path, base)


@lru_cache(maxsize=512)
def _recorded(cwd, base, result):
    # Both commits are pinned, so the answer never changes.
    return tuple(changes(cwd, base, result))


def files(store, session, candidate):
    """(state, rows) of the live or recorded result against the pinned base."""
    path, saved = candidate.get("worktreePath"), candidate.get("resultSha")
    try:
        if saved and (session.get("outcome") or session.get("pendingResolution") or not path):
            return "ok", list(_recorded(str(store.repo), session["snapshotSha"], saved))
        return ("ok", live(path, session["snapshotSha"])) if path else ("none", [])
    except (ValueError, OSError):
        return "unavailable", []


def edited(path, pinned):
    """Whether the files or the index of a candidate differ from its pinned result, or None if it cannot be read."""
    if not pinned:
        return False
    if not path:
        return None
    try:
        if live(path, pinned):
            return True
        saved = snapshots.index_tree_sha_of(path, pinned)
        with _index(path) as env:
            # As in the owner, a result without a saved index counts as edited.
            return not saved or gitfacts.git(path, "diff", "--cached", "--quiet", "--ignore-submodules=none", saved,
                                             ok=(0, 1), env=env)[0] == 1
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        return None


def has_unsaved(path):
    """Whether the owner's `git add -A` leaves out an edit outside the sparse checkout or behind a skip-worktree mark.

    The marks cannot tell it, because any `git status` in a sparse candidate removes them from edited files."""
    found = []
    for config, more in ((PRIVATE, ()), ((*PRIVATE, *PRESENT), ("--sparse",))):
        with _private(path, config=config) as env:
            found.append(gitfacts.git(path, *config, "-c", "core.ignoreStat=false", "add", "--dry-run", "-A", *more,
                                      ok=(0, 1, 128), env=env))     # 1: a new file outside, 128: the owner fails too.
    return found[0] != found[1]


def sums(rows):
    return {"files": len(rows), "added": sum(row["added"] or 0 for row in rows),
            "removed": sum(row["removed"] or 0 for row in rows)}


# ---- what the user confirms ----
def _content(path):
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return ["link", os.readlink(path)]
        if stat.S_ISDIR(info.st_mode):
            return ["folder", gitfacts.git(path, "rev-parse", "HEAD", ok=(0, 128))[1]]
        if not stat.S_ISREG(info.st_mode):
            return ["special", info.st_mode]
        found = hashlib.sha256()
        with open(path, "rb") as handle:
            for part in iter(lambda: handle.read(1024 * 1024), b""):
                found.update(part)
        return [info.st_mode & 0o111, found.hexdigest()]
    except (FileNotFoundError, NotADirectoryError):
        # A parent folder that has become a file leaves no file below it.
        return ["missing"]


def _changed(cwd, env):
    """The paths of each tracked change and new file. A rename has two."""
    fields, found = gitfacts.git(cwd, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                                 "--ignore-submodules=none", env=env)[1].split("\0"), []
    while fields:
        field = fields.pop(0)
        if field:
            found.append([field[3:], *([fields.pop(0)] if "R" in field[:2] or "C" in field[:2] else [])])
    return found


def tree(path, contents=True):
    """HEAD, branch and number of changes. `contents` adds the rest that an adoption reads or could overwrite."""
    head, branch = _head(path)
    with _index(path) as env:
        changed, index = _changed(path, env), gitfacts.git(path, "ls-files", "--stage", "-z", env=env)[1]
    found = {"head": head, "branch": branch, "changes": len(changed)}
    if not contents:
        return found
    # What Git makes of the changed files depends on attributes and filter programs in any place. --info-only computes
    # the objects that the owner's `git add -A` would save, and writes none.
    with _private(path, "".join(f"{name}\0" for name in sorted(set().union(*changed))),
                  ("--add", "--remove", "--replace", "--info-only", "--stdin")) as env:
        index += gitfacts.git(path, "ls-files", "--stage", "-z", env=env)[1]
    settings = gitfacts.git(path, "config", "-z", "--get-regexp", CAPTURE, ok=(0, 1))[1]
    names = {gitfacts.git_line(path, "rev-parse", "--git-path", "info/attributes")}.union(*changed)
    return {**found, "index": hashlib.sha256(os.fsencode(index + settings)).hexdigest(), "files": [
        [os.fsencode(name).hex(), _content(os.path.join(path, name))] for name in sorted(names)]}
