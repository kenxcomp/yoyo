"""Breakpoints, retry sessions and guarded adoption, on top of the retry store (contract, section 9.4)."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat

from communication.contracts import digest, require
from inquiry.wire import is_text
from retirement import gitfacts
from retry import snapshots
from retry.panel import RetryPanelApp
from retry.store import RetryStore

from . import LOCK_WAIT, Refused
from .operations import Plan, attempt, instruction

MAX_RUNS, TEXT_LIMIT = 200, 1024 * 1024
ROUTE, CREATES = ("provider", "model", "effort"), ("snapshot.create", "session.plan")
CHANGES = {"A": "added", "M": "modified", "D": "deleted", "T": "type_changed"}
DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none", "--raw", "--numstat",
        "--no-abbrev", "-z")
OFFERS = {"unchanged": ["adopt"], "resumable": ["resume", "cancel"], "uncertain": ["finalize", "abandon"]}
FIXED = {"resume": "resumable", "cancel": "resumable", "finalize": "uncertain", "abandon": "uncertain",
         "cleanup": "adopted"}
ENDS = ("cancel", "abandon")


def parse_runs(value):
    """`recentRuns` of one thread read. They prove no decision of the user."""
    require(isinstance(value, list) and len(value) <= MAX_RUNS, "invalid runs")
    for row in value:
        require(isinstance(row, dict) and is_text(row.get("runId")) and type(row.get("ordinal")) is int
                and is_text(row.get("status")), "invalid run")
        require(all(row.get(name) is None or isinstance(row[name], str)
                    for name in ("providerInstanceId", "executedModel", "model", "effort")), "invalid run")
    require(all(len({row[name] for row in value}) == len(value) for name in ("runId", "ordinal")), "repeated run")
    return value


def _open(path, thread):
    """(store, data). A store that cannot be read is damaged and is never replaced."""
    store = RetryStore(path, thread)
    try:
        data = store.load()
        require(all(isinstance(row, dict) for name in ("snapshots", "sessions") for row in data[name]), "invalid store")
        return store, data
    except (ValueError, OSError, KeyError, AttributeError, TypeError, RecursionError):
        raise Refused("records_damaged") from None


def _row(rows, name):
    found = next((row for row in rows if row["id"] == name), None)
    if found is None:
        raise Refused("unknown_target")
    return found


# ---- files of a candidate ----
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


def _changes(cwd, *revisions):
    """[{path, change, added, removed}] between two commits, or between one commit and the files on disk.

    It only reads: no index refresh, no object, no filter for display."""
    fields, rows = gitfacts.git(cwd, *DIFF, *revisions, "--")[1].split("\0"), {}
    while fields:
        field = fields.pop(0)
        if field.startswith(":"):
            before, after, _old, _new, letter = field[1:].split(" ")
            path = fields.pop(0)
            rows[path] = {"path": path, "change": CHANGES.get(letter[0], "unknown"), "added": None, "removed": None,
                          "link": "160000" in (before, after)}
        elif field:
            added, removed, path = field.split("\t", 2)
            if added != "-" and not rows[path]["link"]:
                rows[path].update(added=int(added), removed=int(removed))
    if len(revisions) == 1:
        for path in _untracked(cwd):
            if path in rows:
                # The file left the index and still exists, so Git compares nothing.
                rows[path].update(change="modified", added=None, removed=None)
            else:
                count = _lines(os.path.join(cwd, path))
                rows[path] = {"path": path, "change": "added", "added": count, "removed": None if count is None else 0}
    return [{name: row[name] for name in ("path", "change", "added", "removed")} for _path, row in sorted(rows.items())]


def _untracked(cwd):
    return [name for name in gitfacts.git(cwd, "ls-files", "--others", "--exclude-standard", "-z")[1].split("\0")
            if name]


@lru_cache(maxsize=512)
def _recorded(cwd, base, result):
    # Both commits are pinned, so the answer never changes.
    return tuple(_changes(cwd, base, result))


def _files(store, session, candidate):
    """(state, rows) of the live or recorded result against the pinned base."""
    path, saved = candidate.get("worktreePath"), candidate.get("resultSha")
    try:
        if saved and (session.get("outcome") or session.get("pendingResolution") or not path):
            return "ok", list(_recorded(str(store.repo), session["snapshotSha"], saved))
        if not path:
            return "none", []
        if snapshots.repo_paths(path)[0] != Path(path).resolve():
            return "unavailable", []
        return "ok", _changes(path, session["snapshotSha"])
    except (ValueError, OSError, RuntimeError):
        return "unavailable", []


def _sums(rows):
    return {"files": len(rows), "added": sum(row["added"] or 0 for row in rows),
            "removed": sum(row["removed"] or 0 for row in rows)}


# ---- the projection ----
def _is_blind(session):
    return bool(session.get("blind")) and not session.get("outcome")


def _hide(text, session):
    """A text of a blind session without the names of its candidates."""
    if not _is_blind(session):
        return text
    names = {str(row[key]) for row in session["candidates"] for key in ("provider", "model", "threadId", "threadLink")
             if row.get(key)}
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(re.escape(name), "…", text, flags=re.I)
    return text


def _backup_of(session):
    """The name of the state before the adoption, or None."""
    return (session.get("preAdoptRef") or "").removeprefix(snapshots.REF_PREFIX) or None


def _remaining(session):
    return [row["id"] for row in session["candidates"] if row.get("worktreePath")]


def _adoption(service, session):
    """(state, offers, cleanup) of the session's own record, or None before an adoption."""
    pending = session.get("pendingResolution")
    if pending:
        state = "resumable" if pending.get("writeStarted") is False else "uncertain"
    elif session.get("adoptedAt") and session.get("outcome") in ("selected", "merged"):
        state = "adopted"
    else:
        return None
    backup = pending.get("backupId") if pending else _backup_of(session)
    wanted, left = service.operations.wants_cleanup(backup), _remaining(session)
    cleanup = {"state": "not_requested" if not wanted else "incomplete" if left else "complete",
               "cleaned": [row["id"] for row in session["candidates"] if not row.get("worktreePath")],
               "retained": left}
    offers = OFFERS.get(state) or (["cleanup"] if cleanup["state"] == "incomplete" else [])
    return {"state": state, "offers": offers, "cleanup": cleanup}


def _candidate(store, session, row, problems):
    state, files = _files(store, session, row)
    if state == "unavailable":
        problems.append(session["id"])
    hidden = _is_blind(session)
    return {"candidateId": row["id"], "alias": row["alias"], "status": row["status"],
            "elapsedMs": row.get("elapsedMs"), "summary": _hide(row.get("summary") or "", session),
            "hasWorktree": bool(row.get("worktreePath")),
            **{name: None if hidden else row.get(name) or None for name in ("threadId", "provider", "model", "effort")},
            "diff": {"state": state, **_sums(files), "unknown": sum(item["added"] is None for item in files)}}


def _session(service, store, session, problems):
    hidden = _is_blind(session)
    return {"sessionId": session["id"], **{name: session.get(name) or None for name in (
                "snapshotId", "createdAt", "mode", "role", "status", "outcome", "winnerId")},
            "blind": bool(session.get("blind")), "revealed": not hidden, "adoption": _adoption(service, session),
            "candidates": [_candidate(store, session, row, problems) for row in sorted(
                session["candidates"], key=lambda row: row["alias"] if hidden else "")]}


def read(service, query):
    checkout, thread = service.contexts.checkout(query["checkoutId"]), query["threadId"]
    service.contexts.scope(checkout, thread)
    if ("sessionId" in query) != ("candidateId" in query):
        raise Refused("invalid_request", "sessionId and candidateId belong together.")
    catalog, runs = (service.contexts.fact(*key) for key in (("catalog", checkout.key), ("runs", checkout.key, thread)))
    shown = {"facts": {"catalog": catalog[0], "runs": runs[0]}, "runs": [
        {"runId": row["runId"], "ordinal": row["ordinal"], "status": row["status"],
         "provider": row.get("providerInstanceId"), "model": row.get("executedModel") or row.get("model")}
        for row in runs[1] or ()], "snapshots": [], "combos": [], "sessions": [], "problems": []}
    problems = []
    try:
        store, data = _open(checkout.path, thread)
        used = {row.get("snapshotId") for row in data["sessions"] if not row.get("outcome")}
        lists = {
            "snapshots": [{"snapshotId": row["id"], "inUse": row["id"] in used, **{name: row.get(name) for name in (
                "label", "createdAt", "sourcePoint", "dirtyCount", "note")}} for row in data["snapshots"]],
            "combos": [{"name": row["name"], "routes": [
                {name: item.get(name) for name in ROUTE} for item in row["routes"]]}
                for row in data.get("savedCombos", ())],
            "sessions": [_session(service, store, row, problems) for row in data["sessions"]]}
    except (Refused, KeyError, TypeError, AttributeError):
        return "damaged", shown, None
    shown.update(lists)
    if "sessionId" in query:
        session = _row(data["sessions"], query["sessionId"])
        shown["files"] = _files(store, session, _row(session["candidates"], query["candidateId"]))[1]
    shown["problems"] = [{"scope": name, "code": "unreadable"} for name in dict.fromkeys(problems)]
    return "partial" if problems else "ok" if any(lists.values()) else "empty", shown, digest(data)


def query_of(call):
    return dict(call.target)


# ---- adoption: what the user confirms ----
def _content(path):
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return ["link", os.readlink(path)]
        if stat.S_ISDIR(info.st_mode):
            return ["folder", gitfacts.git(path, "rev-parse", "HEAD", ok=(0, 128))[1]]
        found = hashlib.sha256()
        with open(path, "rb") as handle:
            for part in iter(lambda: handle.read(1024 * 1024), b""):
                found.update(part)
        return [info.st_mode & 0o111, found.hexdigest()]
    except FileNotFoundError:
        return ["missing"]


def _tree(path):
    """Everything an adoption reads or could overwrite: HEAD, branch, index, and changed and new files."""
    changes = gitfacts.tree_status(path)[0]
    return {"head": gitfacts.git_line(path, "rev-parse", "HEAD"),
            "branch": gitfacts.git(path, "symbolic-ref", "-q", "--short", "HEAD", ok=(0, 1))[1].strip() or None,
            "index": hashlib.sha256(os.fsencode(gitfacts.git(path, "ls-files", "--stage", "-z")[1])).hexdigest(),
            "changes": len(changes), "files": [[os.fsencode(name).hex(), _content(os.path.join(path, name))]
                                               for name in sorted({name for row in changes for name in row[1:]})]}


def _seen(store, session, kind, winner, backup):
    """(digest of the state that the user confirms, the checkout). The start check computes it again."""
    tree = _tree(store.repo)
    return digest([kind, session, backup, None if kind == "cleanup" else tree,
                   _tree(winner["worktreePath"]) if kind == "adopt" else None]), tree


def _case(service, data, params):
    """(session, winner, pending record) of an adoption step that the state of the session offers."""
    kind, session = params["kind"], _row(data["sessions"], params["sessionId"])
    if kind != "adopt" and kind not in FIXED or (kind == "adopt") != (params["winnerId"] is not None) or (
            kind != "adopt" and "keepOthers" in params):
        raise Refused("invalid_request", "The kind is unknown, or winnerId and keepOthers do not belong to it.")
    found, pending = _adoption(service, session), session.get("pendingResolution") or {}
    winner = _row(session["candidates"], params["winnerId"] or pending.get("winnerId") or session.get("winnerId"))
    if (found["state"] if found else "adopt") != FIXED.get(kind, "adopt"):
        raise Refused("owner_refused", data={"reason": "the session does not allow this step now"})
    if kind == "adopt" and (session.get("outcome") or session["mode"] != "worktree" or winner["status"] != "completed"
                            or not winner.get("worktreePath")):
        raise Refused("owner_refused", data={
            "reason": "only a completed candidate of an open worktree session can be adopted"})
    return session, winner, pending


def _place(service, call):
    checkout, thread = service.contexts.checkout(call.target["checkoutId"]), call.target["threadId"]
    service.contexts.scope(checkout, thread)
    return (checkout, thread, *_open(checkout.path, thread))


def prepare(service, call):
    _checkout, _thread, store, data = _place(service, call)
    kind = call.params["kind"]
    session, winner, pending = _case(service, data, call.params)
    pinned = pending.get("resultSha") or (winner.get("resultSha") if session.get("outcome") else None)
    backup = pending.get("backupId") or _backup_of(session) or "preadopt-" + secrets.token_hex(4)
    try:
        expected, tree = _seen(store, session, kind, winner, backup)
        path = winner.get("worktreePath")
        files = _changes(str(store.repo), session["snapshotSha"], pinned) if pinned else _changes(
            path, session["snapshotSha"])
        edited = bool(pinned and path and os.path.isdir(path) and _changes(path, pinned))
    except (ValueError, OSError):
        raise Refused("owner_refused", data={"reason": "the candidate or the checkout cannot be read"}) from None
    return expected, {
        "kind": kind, "sessionId": session["id"], "winnerId": winner["id"], "alias": winner["alias"],
        "resultSha": pinned, "backupId": backup, "candidateEdited": edited,
        "keepOthers": call.params.get("keepOthers", True), "others": [
            {"candidateId": row["id"], "alias": row["alias"], "status": row["status"],
             "hasWorktree": bool(row.get("worktreePath"))} for row in session["candidates"] if row is not winner],
        **_sums(files), "destination": {"branch": tree["branch"], "head": tree["head"],
                                        "dirtyCount": tree["changes"]}}, backup


# ---- writes ----
def _adopt(service, call, store, data, owner):
    """The Plan of a confirmed adoption step."""
    kind, keep, backup = call.params["kind"], call.params.get("keepOthers", True), call.facts
    session, winner, pending = _case(service, data, call.params)
    name = session["id"]

    def unchanged():
        now = _row(store.load()["sessions"], name)
        if _seen(store, now, kind, _row(now["candidates"], winner["id"]), backup)[0] != call.expected:
            raise Refused("state_changed", "The candidate, the checkout or the session has changed.")

    def cleanup(start):
        store.cleanup_session_worktrees(name, prune=False, wait=LOCK_WAIT, start=start)

    def run(writing):
        if kind == "cleanup":
            return cleanup(writing.start(unchanged))
        ends = kind in ENDS
        try:
            store.resolve_session(
                name, outcome="cancelled" if ends else pending.get("outcome") or "selected",
                winner_id="" if ends else winner["id"], adopt=not ends, cleanup=False, backup_id=backup,
                confirm_pending=kind if kind in ("finalize", "abandon") else "", wait=LOCK_WAIT,
                start=writing.start(unchanged))
        except (ValueError, KeyError) as exc:
            left = _row(store.load()["sessions"], name).get("pendingResolution") or {}
            if writing.begun and kind == "adopt" and left.get("backupId") == backup:
                # The owner stopped inside the adoption, so its record decides what the user sees.
                raise RuntimeError("the adoption is unfinished") from exc
            raise
        if kind == "adopt" and not keep:
            # Its own start check. The adoption stands, whatever becomes of the cleanup.
            attempt(lambda: cleanup(writing.start()))
        return None

    return Plan(run, owner, {"sessionId": name, "backupId": backup, "winnerId": winner["id"]},
                keep if kind == "adopt" else None, True)


def _app(service, call, checkout, thread, store):
    """The panel's own validators with the facts that this action needs."""
    anchor, runs, models = call.params.get("anchor"), [], {}
    if anchor and anchor["type"] != "checkpoint":
        runs = service.contexts.need("runs", checkout.key, thread)
        if anchor["type"] == "run" and all(row["runId"] != anchor["runId"] for row in runs):
            raise Refused("unknown_target", "The thread has no such run.")
    if call.action == "session.plan":
        models = service.contexts.need("catalog", checkout.key)
        if bool(anchor) == ("snapshotId" in call.params):
            raise Refused("invalid_request", "Exactly one of snapshotId and anchor is needed.")
    return RetryPanelApp(store, models, runs=runs)


def plan(service, call):
    checkout, thread, store, data = _place(service, call)
    owner, params, action = {"repository": checkout.path, "threadId": thread}, call.params, call.action
    if action == "adopt.confirm":
        return _adopt(service, call, store, data, owner)
    snapshot = params.get("snapshotId") or "snap-" + secrets.token_hex(4)
    session = params.get("sessionId") or "retry-" + secrets.token_hex(4)
    if "snapshotId" in params:
        _row(data["snapshots"], snapshot)
    if action == "session.close":
        if _row(data["sessions"], session).get("pendingResolution"):
            raise Refused("owner_refused", data={"reason": "the session has an unfinished adoption"})
        if params["outcome"] not in ("selected", "all_rejected", "cancelled"):
            raise Refused("invalid_request", "Unknown outcome.")
    app = _app(service, call, checkout, thread, store) if action in CREATES else None
    resources = {"sessionId": session} if action.startswith("session.") else {}
    if action in CREATES or action.startswith("snapshot."):
        resources["snapshotId"] = snapshot

    def unchanged():
        if digest(store.load()) != call.expected:
            raise Refused("state_changed")

    def create(guard):
        point = app._resolve_anchor(params["anchor"]) if "anchor" in params else None
        common = {"source_point": point, "origin": app._origin_for_run(point), "prompt": params.get("prompt", ""),
                  "message": f"t3-retry {params.get('label') or snapshot} (operation {call.operation})", **guard}
        if action == "snapshot.create":
            store.create_snapshot(label=params.get("label", ""), note=params.get("note", ""), snapshot_id=snapshot,
                                  **common)
        else:
            store.plan_session(
                snapshot_id=params.get("snapshotId"), candidates=app._validate_candidates(params["candidates"]),
                mode=params.get("mode", "worktree"), problem="", reason="", blind=params.get("blind", False),
                origin_prompt=params.get("originPrompt", ""), replace_prompt=params.get("replacePrompt", False),
                session_id=session, auto_snapshot_id=snapshot, **common)

    def run(writing):
        guard = {"wait": LOCK_WAIT, "start": writing.start(unchanged)}
        if action in CREATES:
            create(guard)
        elif action == "snapshot.rename":
            store.rename_snapshot(snapshot, params["label"], **guard)
        elif action == "snapshot.delete":
            store.delete_snapshot(snapshot, **guard)
        elif action == "combo.save":
            store.save_combo(params["name"], params["routes"], **guard)
        elif action == "combo.delete":
            store.delete_combo(params["name"], **guard)
        else:
            store.resolve_session(session, outcome=params["outcome"], winner_id=params["winnerId"] or "", cleanup=False,
                                  **guard)
        return _result(action, params, resources, thread)

    return Plan(run, owner, resources)


def _result(action, params, resources, thread):
    if action.startswith("combo."):
        return {"name": params["name"]}
    if action != "session.plan":
        return dict(resources)
    text = (f"Run /t3-retry for existing session {resources['sessionId']}. Dispatch its pending candidates only. "
            "Do not create another session.")
    return {**resources, "instruction": instruction("compose", thread, text=text)["instruction"]}


# ---- the owner's record decides ----
def _leftovers(store, entry):
    """What a crash left under the names that the operation had chosen. It stays."""
    ids, refs, paths = entry["resources"], [], []
    if entry["action"] in ("snapshot.create", "snapshot.delete") or "anchor" in entry["params"]:
        refs.append(snapshots.REF_PREFIX + ids["snapshotId"])
    if entry["action"] == "session.plan":
        refs.append(f"{snapshots.REF_PREFIX}sess-{ids['sessionId']}")
        listed = gitfacts.worktrees(store.repo)
        paths = [snapshots.candidate_worktree_path(store.repo, ids["sessionId"], f"c{number}")
                 for number in range(1, len(entry["params"]["candidates"]) + 1)]
        paths = [path for path in paths if path in listed or os.path.lexists(path)]
    return [{"kind": "ref", "name": name} for name in refs if gitfacts.git(
        store.repo, "show-ref", "--verify", "--quiet", name, ok=(0, 1))[0] == 0] + [
            {"kind": "worktree", "name": path} for path in paths]


def _classify_adoption(service, entry, session):
    ids, kind = entry["resources"], entry["params"]["kind"]
    pending, outcome, left = session.get("pendingResolution"), session.get("outcome") or None, _remaining(session)
    found = _adoption(service, session) or {"state": "unchanged", "offers": OFFERS["unchanged"], "cleanup": None}
    state, shown, offers = "failed", found["state"], found["offers"]
    if kind == "cleanup":
        state = "completed" if entry["state"] == "completed" or not left else "failed"
    elif pending and pending.get("backupId") == ids["backupId"]:
        state = "interrupted" if shown == "resumable" else "uncertain"
    elif pending:
        # Another adoption has begun since then. This one has left nothing.
        shown, offers = "unchanged", []
    elif shown == "adopted" and kind not in ENDS and (
            session["winnerId"], _backup_of(session)) == (ids["winnerId"], ids["backupId"]):
        state = "completed"
    elif outcome:
        state = "completed" if outcome == "cancelled" and kind in ENDS else "failed"
        shown, offers = "ended_otherwise", []
    return state, {"state": shown, "sessionId": session["id"], "winnerId": session.get("winnerId") or ids["winnerId"],
                   "outcome": outcome, "preAdoptRef": session.get("preAdoptRef") or None,
                   "adoptedAt": session.get("adoptedAt"), "cleanup": found["cleanup"]}, [], offers


def classify(service, entry):
    """(state, result, leftovers, offers) of an operation without a recorded end. It only reads."""
    store, data = _open(entry["owner"]["repository"], entry["owner"]["threadId"])
    action, ids, params = entry["action"], entry["resources"], entry["params"]
    if action == "adopt.confirm":
        return _classify_adoption(service, entry, _row(data["sessions"], ids["sessionId"]))
    kind = action.partition(".")[0]
    if kind == "combo":
        row = next((row for row in data.get("savedCombos", ()) if row["name"] == params["name"].strip()), None)
        done = row is None if action == "combo.delete" else bool(row) and _routes(row["routes"]) == _routes(
            params["routes"])
    else:
        row = next((row for row in data[kind + "s"] if row["id"] == ids[kind + "Id"]), None)
        done = {"snapshot.delete": row is None, "session.close": row and row.get("outcome") == params.get("outcome"),
                "snapshot.rename": row and row["label"] == params.get("label", "").strip()}.get(action, row)
    left = _leftovers(store, entry) if action in CREATES and not done or action == "snapshot.delete" and done else []
    return ("completed" if done else "failed",
            _result(action, params, ids, entry["owner"]["threadId"]) if done else None, left, [])


def _routes(rows):
    return [[(row.get(name) or "").strip() for name in ROUTE] for row in rows]
