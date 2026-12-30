"""The one decoder of T3 host answers: project rows, thread listing rows, read headers and message items.

T3 Code 0.1.18 leaves a field out when it has its default value, and it sends this compact form only to a caller inside
a thread. Both forms can come from one host, so the payload and its page decide, never a version number. Explicit
values are checked first, and only a key that the host is known to leave out gets a default. Everything here is pure:
it raises ValueError, and the caller gives the error its own meaning.
"""
import re

from .contracts import require


class Missing(ValueError):
    """A header without a field that the caller needs."""


# ---- types ----
def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_count(value):
    return type(value) is int and value >= 0


def _is_flag(value):
    return type(value) is bool


def _is_list(value):
    return isinstance(value, list)


def _is_string(value):
    return isinstance(value, str)


def _is_group(value):
    return isinstance(value, dict) and is_text(value.get("id"))


def _or_null(check):
    return lambda value: value is None or check(value)


def _check(raw, fields, name):
    """Check the type of each field that is there."""
    for field, is_valid in fields.items():
        require(field not in raw or is_valid(raw[field]), f"invalid {name}: {field}")


def _check_times(raw, name):
    """A flag that denies a state cannot stand beside the time of that state. A state without a time is legal."""
    for flag, at in (("settled", "settledAt"), ("archived", "archivedAt")):
        require(raw.get(flag) is not False or raw.get(at) is None, f"contradictory {name}: {flag} and {at}")


def _has_marker(raw, markers):
    """Whether a field has exactly a value at which the compact form leaves it out."""
    return any(field in raw and any(type(raw[field]) is type(value) and raw[field] == value for value in values)
               for field, values in markers.items())


_TIMES = dict.fromkeys(("settledAt", "archivedAt", "snoozedUntil"), _or_null(is_text))


# ---- t3_project_list and t3_project_read ----
_PROJECT = {**dict.fromkeys(("id", "title", "workspaceRoot"), is_text),
            **dict.fromkeys(("archivedAt", "deletedAt", "pinnedAt"), _or_null(is_text)),
            "repositoryIdentity": _or_null(lambda value: isinstance(value, dict))}
_IDENTITY = {"canonicalKey": is_text, "locator": _or_null(lambda value: isinstance(value, dict)),
             **dict.fromkeys(("name", "displayName"), _or_null(_is_string))}
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", re.IGNORECASE)
_PATH_PART = re.compile(r"(?!\.{1,2}$)[\w.~+@-]+")


def project(raw):
    """A project row in which each nullable field that the host leaves out is null."""
    require(isinstance(raw, dict) and all(name in raw for name in ("id", "title", "workspaceRoot")),
            "invalid project row")
    try:
        _check(raw, _PROJECT, "project row")
        identity = raw.get("repositoryIdentity") or {}
        _check(identity, _IDENTITY, "project row")
        _check(identity.get("locator") or {}, {"remoteUrl": _or_null(_is_string)}, "project row")
    except ValueError:
        raise ValueError("invalid project row") from None
    return {**dict.fromkeys(("archivedAt", "deletedAt", "pinnedAt", "repositoryIdentity")), **raw}


def has_reduced_identity(row):
    """Whether the row shows its repository only by the canonical key."""
    identity = row["repositoryIdentity"]
    return identity is not None and identity.get("locator") is None


def remote_url(row):
    """The remote URL of a full identity, or None."""
    url = ((row["repositoryIdentity"] or {}).get("locator") or {}).get("remoteUrl")
    return url if is_text(url) else None


def hosted_path(key):
    """The repository path in a canonical key of the form host/owner/…/name, or None for every other key."""
    host, *path = key.split("/") if isinstance(key, str) else [""]
    hosted = _HOST.fullmatch(host) and len(path) >= 2 and all(map(_PATH_PART.fullmatch, path))
    return "/".join(path) if hosted else None


# ---- t3_thread_list ----
_LISTED_FLAGS = ("settled", "snoozed", "pinned", "waitingForInput", "blockedOnThreadWait", "archived")
_ROW = {**dict.fromkeys(("projectId", "title", "status", "latestRunId", "relationshipToParent", "interactionMode"),
                        _or_null(_is_string)),
        "threadId": is_text, "parentThreadId": _or_null(is_text), "group": _or_null(_is_group), **_TIMES,
        # A null flag or list proves nothing, but it does not spoil the rest of the row.
        **dict.fromkeys(_LISTED_FLAGS, _or_null(_is_flag)),
        **dict.fromkeys(("pendingBackgroundTasks", "pullRequests"), _or_null(_is_list)),
        **dict.fromkeys(("pullRequestCount", "openPullRequestCount"), _or_null(_is_count))}
# The values at which the host leaves a field out of a compact row. A row that still shows one has the full form.
_ROW_MARKERS = {**dict.fromkeys(("pinned", "waitingForInput", "blockedOnThreadWait"), (False,)),
                **dict.fromkeys(("pendingBackgroundTasks", "pullRequests"), ([],)),
                **dict.fromkeys(("pullRequestCount", "openPullRequestCount"), (0,)),
                **dict.fromkeys(("linkedPullRequest", "parentThreadId", "relationshipToParent"), (None,)),
                "interactionMode": ("default",)}
_ROW_DEFAULTS = {"pinned": False, "waitingForInput": False, "blockedOnThreadWait": False}
_ROW_RESULT = ("threadId", "projectId", "title", "status", "settled", "pinned", "group", "latestRunId",
               "waitingForInput", "pendingBackgroundTasks", "relationshipToParent", "parentThreadId",
               "blockedOnThreadWait")


def page_project(page):
    """The project that a listing page names, or None for a page of all projects."""
    project_id = page.get("projectId")
    require(project_id is None or is_text(project_id), "invalid projectId of a listing page")
    return project_id


def _is_compact(raw, project_id):
    markers = _ROW_MARKERS if project_id is None else {**_ROW_MARKERS, "projectId": (project_id,)}
    return ({"settledAt", "snoozedUntil"} <= raw.keys() and is_text(raw.get("status"))
            and not {"settled", "snoozed", "latestRunId"} & raw.keys() and not _has_marker(raw, markers))


def listing_row(raw, project_id=None, *, stored=False):
    """The canonical row of a listing. A field that proves nothing is null.

    `project_id` is the project of the row's own page. `stored` marks a row that was decoded before, which gets no
    default. `archived` is true or null: a listing never proves that a thread is not archived. `showsRun` says whether
    the host sent `latestRunId` at all.
    """
    require(isinstance(raw, dict) and "threadId" in raw, "invalid thread row")
    _check(raw, _ROW, "thread row")
    _check_times(raw, "thread row")
    require(project_id is None or raw.get("projectId") in (None, project_id), "a thread row of another project")
    row = {name: raw.get(name) for name in _ROW_RESULT}
    if not stored and _is_compact(raw, project_id):
        defaults = {**_ROW_DEFAULTS, "pendingBackgroundTasks": [], "projectId": project_id,
                    "settled": raw["settledAt"] is not None}
        row.update({name: value for name, value in defaults.items() if name not in raw})
    row["archived"] = True if raw.get("archived") or raw.get("archivedAt") is not None else None
    row["showsRun"] = "latestRunId" in raw
    return row


# ---- the `thread` object of t3_thread_read ----
_HEADER = {**dict.fromkeys(("projectId", "title", "link", "latestRunId", "activeRunId", "branch", "worktreePath",
                            "parentThreadId", "relationshipToParent"), _or_null(_is_string)),
           **dict.fromkeys(("threadId", "status"), is_text), **_TIMES,
           **dict.fromkeys(("archived", "settled", "snoozed"), _is_flag),
           **dict.fromkeys(("runCount", "itemCount", "pendingRequestCount"), _is_count),
           # The host sends these only when they are set.
           **dict.fromkeys(("pinned", "waitingForInput", "blockedOnThreadWait"), _is_flag),
           "pendingBackgroundTasks": _is_list, "group": _is_group}


def header(raw, *required):
    """The checked `thread` object. An older page shows only the thread itself, so each caller names what it needs.

    A null in a field that the caller did not name proves nothing, like an absent one.
    """
    require(isinstance(raw, dict), "invalid thread header")
    _check(raw, {field: is_valid if field in required else _or_null(is_valid) for field, is_valid in _HEADER.items()},
           "thread header")
    _check_times(raw, "thread header")
    for name in required:
        if name not in raw:
            raise Missing(f"the field {name} is absent")
    return raw


# ---- the items of t3_thread_read ----
_UNSET = (None, "")
_ITEM_MARKERS = {"visibility": ("local",), "status": ("completed",), "textTruncated": (False,),
                 **dict.fromkeys(("messageId", "createdBy", "creationSource", "title"), _UNSET)}
_PROVENANCE = {**dict.fromkeys(("visibility", "sourceThreadId"), is_text),
               **dict.fromkeys(("messageId", "createdBy", "creationSource", "senderThreadId"), _or_null(_is_string))}


def message(raw, thread):
    """An item of this thread with the source and the completeness of its text.

    Nothing here vouches for an author, a sender or a run. A present value stays as it is, also a wrong one, so it fails
    the comparison of the reader.
    """
    item = dict(raw)
    if not _has_marker(raw, {**_ITEM_MARKERS, "sourceThreadId": (thread,)}):
        item = {"visibility": "local", "sourceThreadId": thread, **item}
    if "nextTextOffset" in raw:
        # The host sends an offset only with a cut text.
        item["textTruncated"] = True
    item.setdefault("textTruncated", False)
    return item


def check_provenance(item):
    """Raise for a value of a wrong type in the fields that say where a message comes from."""
    _check(item, _PROVENANCE, "message item")


def has_valid_provenance(item):
    """Whether no field that says where the message comes from has a value of a wrong type. An absent one is legal."""
    try:
        check_provenance(item)
    except ValueError:
        return False
    return True


def is_local(item, thread):
    """Whether the message was written in this thread itself and not taken over from another one.

    A wrong type in any field of its provenance leaves the message unproven, also when the reader ignores that field.
    """
    return (item.get("visibility") == "local" and item.get("sourceThreadId") == thread
            and has_valid_provenance(item))
