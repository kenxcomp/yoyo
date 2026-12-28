"""Find and read autonomous sessions for review. Never writes and never takes a lock.

t3-autonomous-state.sh owns these files. It replaces them atomically and writes the archive copy before it marks the
live file disabled, so a reader always sees one complete version.
"""
from dataclasses import dataclass, replace
import errno
import hashlib
import os
from pathlib import Path
import re
import stat

from communication.contracts import decode, require
from communication.group_store import normalize_target_ref
from standing.context import STATE_LIMIT

SESSION_ID = re.compile(r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._:-]{3,79}")


@dataclass(frozen=True)
class Selector:
    session: str = ""
    group: str = ""
    target_ref: str = ""
    coordinator: str = ""

    def matches(self, data):
        refs = (data.get("targetRef"), f"refs/heads/{data.get('targetBranch')}")
        if self.session and data["sessionId"] != self.session:
            return False
        if self.target_ref and normalize_target_ref(self.target_ref) not in refs:
            return False
        if self.group:
            # As in the shell engine, an explicit group decides and the coordinator is not compared.
            return data.get("groupId") == self.group
        return not self.coordinator or self.coordinator in (
            data.get("coordinatorThreadId"), data.get("coordinatorKey"))


@dataclass(frozen=True)
class Source:
    """One session by ID. Both paths are kept, so a reload still works after `disable` or a new session in the slot."""
    session_id: str
    live: object        # Path, or None when only the archive exists
    archive: Path

    def load(self):
        problem = None
        for path in filter(None, (self.live, self.archive)):
            try:
                data = _read(path)
            except (ValueError, OSError) as exc:
                problem = exc
                continue
            if data and data["sessionId"] == self.session_id:
                return data
        raise ValueError(f"无法读取会话 {self.session_id}：{problem or '记录不存在'}")


def scope_context(ctx, scope):
    """The Context whose project directory holds sessions enabled with --scope. The key matches the shell engine."""
    if not scope:
        return ctx
    raw = os.fsencode(f"scope:{scope}")
    slug = re.sub(rb"[^A-Za-z0-9._-]+", b"-", raw).strip(b"-")[:32].decode("ascii")
    return replace(ctx, project_key=f"{slug}-{hashlib.sha256(raw).hexdigest()[:12]}")


def _read(path):
    """Session data, or None when there is no file. A symlink counts as no file, as in the shell engine."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None
        raise
    with os.fdopen(fd, "rb") as handle:
        require(stat.S_ISREG(os.fstat(handle.fileno()).st_mode), "会话记录不是普通文件")
        raw = handle.read(STATE_LIMIT + 1)
    require(len(raw) <= STATE_LIMIT, "会话记录过大")
    try:
        data = decode(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("会话记录已损坏") from exc
    require(isinstance(data, dict) and data.get("schemaVersion") == 1 and isinstance(data.get("sessionId"), str)
            and SESSION_ID.fullmatch(data["sessionId"]), "会话记录已损坏或版本不受支持")
    return data


def _slots(project):
    """([(path, data)], unreadable paths) of every session slot, standalone and grouped."""
    found, unreadable = [], []
    for kind in ("sessions", "groups"):
        folder = project / kind
        for name in sorted(os.listdir(folder)) if folder.is_dir() else ():
            if not name.endswith(".json"):
                continue
            try:
                data = _read(folder / name)
            except (ValueError, OSError):
                unreadable.append(folder / name)
                continue
            if data:
                found.append((folder / name, data))
    return found, unreadable


def find(ctx, selector):
    """Return the Source to review, or None when the project has no session and nothing was selected."""
    require(not selector.session or SESSION_ID.fullmatch(selector.session), "会话 ID 无效")
    project = ctx.base / ctx.project_key
    slots, unreadable = _slots(project)
    slots = [item for item in slots if selector.matches(item[1])]

    def source(path, session_id):
        return Source(session_id, path, project / "archive" / f"{session_id}.json")

    if selector.session:
        found = source(slots[0][0] if slots else None, selector.session)
        require(selector.matches(found.load()), "会话与所选的项目组、目标分支或协调线程不一致")
        return found
    active = [item for item in slots if item[1].get("enabled")]
    if len(active) > 1:
        names = "、".join(data["sessionId"] for _, data in active)
        raise ValueError(f"有多个正在运行的会话，请用 --session 指定其中一个：{names}")
    if not slots:
        require(not unreadable, "会话记录已损坏，请用 --session 指定已存档的会话")
        require(selector == Selector(), "没有符合条件的会话")
        return None
    path, data = active[0] if active else max(slots, key=lambda item: str(item[1].get("updatedAt") or ""))
    return source(path, data["sessionId"])


def listing(ctx, limit):
    """([(Source, data, archived)], IDs or names that cannot be read) of one project or scope, live sessions first.

    At most `limit` archived sessions are read, the most recently changed ones."""
    project = ctx.base / ctx.project_key
    slots, damaged = _slots(project)
    folder = project / "archive"

    def source(path, session_id):
        return Source(session_id, path, folder / f"{session_id}.json")

    found = [(source(path, data["sessionId"]), data, False) for path, data in slots[:limit]]
    seen, unreadable = {row[1]["sessionId"] for row in found}, [path.stem for path in damaged]
    files = [item for item in os.scandir(folder) if item.name.endswith(".json")] if folder.is_dir() else []
    files.sort(key=lambda item: item.stat(follow_symlinks=False).st_mtime_ns, reverse=True)
    for item in files[:limit]:
        name = item.name[:-len(".json")]
        if name in seen or not SESSION_ID.fullmatch(name):
            continue
        try:
            data = _read(folder / item.name)
            require(data is None or data["sessionId"] == name, "会话记录已损坏")
        except (ValueError, OSError):
            unreadable.append(name)
            continue
        if data:
            found.append((source(None, name), data, True))
    return found, unreadable


def _of_repository(project):
    """Whether the first readable session names a repository. It only saves the reading of the other ones."""
    for path in (item for kind in ("sessions", "groups", "archive") for item in (project / kind).glob("*.json")):
        try:
            data = _read(path)
        except (ValueError, OSError):
            continue
        if data:
            return bool(data.get("gitCommonDir"))
    return True


def scopes(ctx, limit):
    """{scope label: listing} of the sessions enabled with --scope, which lie beside the repositories.

    The name of a directory proves nothing. Each session must record no repository, this directory as its key, and a
    label that gives the same key."""
    found = {}
    names = sorted(os.listdir(ctx.base)) if ctx.base.is_dir() else []
    for name in names[:limit]:
        if (ctx.base / name).is_symlink() or _of_repository(ctx.base / name):
            continue
        rows, unreadable = listing(replace(ctx, project_key=name), limit)
        labels = {data["scopeLabel"] for _source, data, _archived in rows
                  if data.get("gitCommonDir") == "" and data.get("projectKey") == name
                  and isinstance(data.get("scopeLabel"), str) and data["scopeLabel"]
                  and scope_context(ctx, data["scopeLabel"]).project_key == name}
        if len(labels) == 1:
            label = labels.pop()
            found[label] = ([row for row in rows if row[1].get("gitCommonDir") == "" and row[1].get("projectKey") == name
                             and row[1].get("scopeLabel") == label], unreadable)
    return found
