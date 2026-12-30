"""The one registration: start, takeover, retirement, liveness, and the rule that a hub thread has no other role."""
import contextlib
import os
import subprocess
import time
from uuid import uuid4

from communication.contracts import require
from communication.group_store import GROUPS_DIR_NAME, wait_flock
from crossrepo import host
from sidebar import layout, records
from sidebar.placement import is_subagent

from . import store
from .store import Stop

READ_AGE = CANDIDATE_SECONDS = 60
PREVIOUS = 20
REFRESH_TURNS = 12
_ROLES = {records.LEAD, records.LEGACY, records.ORPHAN, *records.DISPATCHERS, *records.WORKERS}


# ---- the current holder ----
def _active(state):
    registry = state and state["registry"]
    return registry if registry and registry["status"] == store.ACTIVE else None


def shown(state):
    registry = state["registry"]
    return {**{name: registry[name] for name in ("threadId", "link", "environment", "status", "turns")},
            "epoch": store.epoch(state)}


def fence(state, args, *, retired=False):
    """Stop every thread that is not the active registered one with this epoch. `retired` also accepts it later."""
    registry = state and state["registry"]
    if (registry and (registry["threadId"], store.epoch(state)) == (args.thread, args.epoch)
            and (retired or registry["status"] == store.ACTIVE)):
        return state
    holder = _active(state)
    raise Stop("superseded", current=holder and {"threadId": holder["threadId"], "link": holder["link"]})


# ---- the refresh of the hub context ----
def _refresh(state):
    """The optional refresh data: the pending token, the last known batch and the doorbells that were built fresh."""
    return state["registry"].setdefault("refresh", {"token": None, "last": None, "calls": {}})


def note_batch(state):
    """Note when the batch got its number. Every command that raises the number calls this."""
    if state["registry"]:
        _refresh(state)["last"] = {"batch": state["batch"]["number"], "at": time.time()}


def doorbell_token(state, number, rev, new):
    """The token of the doorbell for this record, or None for a normal one. A repeat gets what the first call had."""
    registry, name = state["registry"], str(number)
    calls = registry.get("refresh", {}).get("calls", {})
    if not new:
        entry = calls.get(name)
        return entry[1] if entry and entry[0] == rev else None
    # Without a `last` of the current number an older version counted the latest turn. Such a hub cannot confirm a
    # refresh, so each new doorbell would clear its context again.
    last = registry.get("refresh", {}).get("last")
    if registry["turns"] < REFRESH_TURNS or not last or last["batch"] != state["batch"]["number"]:
        calls.pop(name, None)
        return None
    refresh = _refresh(state)
    refresh["token"] = refresh["token"] or uuid4().hex
    known = {str(row["number"]) for kind in (store.ITEMS, store.REQUESTS) for row in state[kind]}
    refresh["calls"] = {**{key: entry for key, entry in refresh["calls"].items() if key in known},
                        name: [rev, refresh["token"]]}
    return refresh["token"]


def is_pending(state, token):
    return token is not None and state["registry"].get("refresh", {}).get("token") == token


def use_token(state, token, started):
    """Use up the pending token, when its run `started` after the last turn was counted. Otherwise change nothing."""
    last = state["registry"].get("refresh", {}).get("last")
    if (not is_pending(state, token) or started is None or not last or last["batch"] != state["batch"]["number"]
            or started <= last["at"]):
        return False
    _refresh(state)["token"] = None
    return True


# ---- who may speak ----
def unusable(state, reads):
    """Why a coordinator speaks to the user directly, or None. `reads` is the saved read of the hub thread."""
    if not state or not state["registry"]:
        return "none"
    if state["registry"]["status"] != store.ACTIVE:
        return store.RETIRED
    holder = state["registry"]["threadId"]
    try:
        return "unproven" if reads.missing(holder) else host.inactive(reads.thread(holder, project=False))
    except ValueError:
        return "unproven"


def _candidate(state):
    """The thread of a `start` that is running now, or None. An old one comes from a killed command."""
    row = state and state["candidate"]
    return row["threadId"] if row and abs(time.time() - row["at"]) <= CANDIDATE_SECONDS else None


def refuse_hub(threads):
    """Refuse a new role for the hub thread. A damaged registry refuses nothing, so coordinators can start."""
    try:
        state = store.read()
    except store.Damaged:
        return
    holder = _active(state)
    for thread in filter(None, (holder and holder["threadId"], _candidate(state))):
        require(thread not in threads, f"thread {thread} is the Kerrigan hub of this machine and takes no other role")


def check_bootstrap(repository, target_ref, stream, thread, request):
    """The rules for a new lead. `request` needs its live launch claim. A dismissed claim never leads its slot."""
    refuse_hub({thread})
    try:
        state = store.read()
    except store.Damaged:
        require(request is None, "the hub state is damaged, so the launch request cannot be proven")
        return
    wanted = str(repository), target_ref, stream.lower()
    claims = [row for row in (state[store.REQUESTS] if state else ()) if row["claimedBy"] == thread
              and row["target"]["groupId"] is None
              and wanted == (row["target"]["repository"], row["target"]["targetRef"], row["target"]["stream"].lower())]
    if request is not None:
        require(any(row["id"] == request and row["state"] == store.CLAIMED for row in claims),
                f"thread {thread} has no live claim of launch request {request} for this slot")
    else:
        live = any(row["state"] == store.CLAIMED for row in claims)
        require(live or not any(map(store.is_revoked, claims)), "the user dismissed the launch of this coordinator")


# ---- roles in the group and flow records ----
def pass_lock(path):
    """Wait until every command that holds this lock now has ended. Without the file nobody holds it."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    with os.fdopen(descriptor) as handle:
        try:
            wait_flock(handle, f"record {path.name}", write=False)
        except ValueError as exc:
            raise store.Busy(str(exc)) from None


def _pass_locks(common):
    """Wait once for each writer that checked before the candidate was stored. A lock that stays busy is an error."""
    groups = common / GROUPS_DIR_NAME
    for path in (groups / "groups.lock", *sorted((groups / "groups").glob("*.lock")),
                 *sorted((common / records.FLOW_DIR_NAME).glob("*.lock"))):
        pass_lock(path)


def _check_roles(thread, project, rows):
    """The repositories that cannot be read. Stops when this thread has a role or its own records are damaged."""
    unchecked, seen, roles = [], set(), []
    if project and all(row["id"] != project for row in rows):
        unchecked.append({"projectId": project, "workspaceRoot": None})
    own_first = sorted(rows, key=lambda row: row["id"] != project)
    for cwd, name in [(".", None), *((row["workspaceRoot"], row["id"]) for row in own_first)]:
        errors = []
        try:
            require(os.path.isdir(cwd), "the folder is missing")
            common = records.common_directory(cwd)
            if common is None or common in seen:
                continue
            _pass_locks(common)
            seen.add(common)
            found = records.load_repository(cwd)
            errors = found.unreadable
            roles += [{"role": kind, "repository": str(common)}
                      for kind in sorted(found.index.kinds((layout.LOCAL, thread)) & _ROLES)]
        except (OSError, subprocess.SubprocessError) as exc:
            errors = [(cwd, type(exc).__name__)]
        except store.Busy:
            raise
        except ValueError as exc:
            errors = [(cwd, str(exc))]
        if errors and not roles and name in (None, project) and os.path.isdir(cwd):
            raise Stop("refused", reason="records_damaged", unreadable=[f"{file}: {error}" for file, error in errors])
        if errors:
            unchecked.append({"projectId": name, "workspaceRoot": cwd})
    if roles:
        raise Stop("refused", reason="role", roles=roles)
    return unchecked


# ---- start ----
def _decide(state, args, reads):
    """The successful outcome of the decision table, or a Stop."""
    holder = _active(state)
    if holder is None:
        return {"outcome": "registered"}
    thread, link = holder["threadId"], holder["link"]
    if thread == args.thread:
        return {"outcome": "reentered"}
    missing = reads.missing(thread)
    if missing:
        raise Stop(**host.evidence_required({thread: missing}))
    row = reads.thread(thread, project=False)
    reason = host.inactive(row)
    if reason:
        return {"outcome": "replaced", "reason": reason}
    if args.takeover == f"{thread}:{store.epoch(state)}":
        return {"outcome": "taken_over"}
    raise Stop("conflict", current={"threadId": thread, "epoch": store.epoch(state), "link": row.get("link") or link})


def _own(args, state, reads):
    """The read of the calling thread, which is no subagent."""
    holder, missing = _active(state), reads.missing(args.thread)
    row = None if missing else reads.thread(args.thread, project=False)
    require(missing or row is not None, "the calling thread does not exist")
    if not missing and is_subagent(row):
        raise Stop("refused", reason="subagent")
    missing = missing or (None if host.is_text(row.get("link")) else "link")
    if missing:
        others = [holder["threadId"]] if holder and holder["threadId"] != args.thread else []
        raise Stop(**host.evidence_required({args.thread: missing, **{
            thread: reads.missing(thread) for thread in others if reads.missing(thread)}}))
    return row


def _withdraw(thread):
    """Remove the own candidate after every result that is no registration."""
    with contextlib.suppress(ValueError, OSError):
        if ((store.read() or {}).get("candidate") or {}).get("threadId") == thread:
            with store.change() as state:
                if state["candidate"] and state["candidate"]["threadId"] == thread:
                    state["candidate"] = None


def start(args):
    try:
        state, damaged = store.read(), False
    except store.Damaged:
        if not args.recover:
            raise
        state, damaged = None, True
    reads, rows = host.Reads(args.read, READ_AGE), host.projects(args.projects, "--projects", archived=True)
    own = _own(args, state, reads)
    _decide(state, args, reads)
    recovered = None
    if damaged:
        # A thread that cannot register must leave the damaged file as it is.
        _check_roles(args.thread, own.get("projectId"), rows)
        recovered = store.recover()
    try:
        # A role writer sees this candidate, or it holds a lock that `_check_roles` waits for.
        with store.change(create=True) as state:
            state["candidate"] = {"threadId": args.thread, "link": own["link"], "at": time.time()}
        unchecked = _check_roles(args.thread, own.get("projectId"), rows)
        with store.change() as state:
            result = _register(state, args, own, reads)
    finally:
        _withdraw(args.thread)
    return {**result, "unchecked": unchecked, "hostCall": layout.organize("pin", args.thread),
            **({"recovered": {"generation": recovered[0], "backup": recovered[1]}} if recovered else {})}


def _register(state, args, own, reads):
    if _candidate(state) != args.thread:
        # Another `start` came later, or this one took too long.
        other, holder = state and state["candidate"], _active(state)
        raise Stop("conflict", current={"threadId": holder["threadId"], "epoch": store.epoch(state),
                                        "link": holder["link"]} if holder else
                   {"threadId": other["threadId"], "epoch": None, "link": other["link"]} if other else None)
    result, old, now = _decide(state, args, reads), state["registry"], time.time()
    if result["outcome"] != "reentered":
        previous = [*(old["previous"] if old else ()), *([{
            **{name: old[name] for name in ("threadId", "epoch", "startedAt")}, "endedAt": now}] if old else ())]
        state["registry"] = {"epoch": (old["epoch"] if old else 0) + 1, "startedAt": now, "status": store.ACTIVE,
                             "environment": layout.LOCAL, "threadId": args.thread, "previous": previous[-PREVIOUS:]}
    state["registry"].update(link=own["link"], turns=0, updatedAt=now)
    state["candidate"] = None
    return {**result, "registration": shown(state)}
