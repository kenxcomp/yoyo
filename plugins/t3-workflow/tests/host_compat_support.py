"""Synthetic wire samples and fixture adapters for compact T3 host responses."""
from copy import deepcopy

STAMP = "2026-01-01T00:00:00.000Z"

FULL_PROJECT = {
    "id": "project-1", "title": "Sample", "workspaceRoot": "/tmp/sample", "archivedAt": None,
    "deletedAt": None, "pinnedAt": None, "trackedFolders": [], "scripts": [],
    "repositoryIdentity": {"canonicalKey": "example.invalid/team/sample",
                           "locator": {"remoteUrl": "git@example.invalid:team/sample.git"}},
}
COMPACT_PROJECT = {
    "id": "project-1", "title": "Sample", "workspaceRoot": "/tmp/sample",
    "repositoryIdentity": {"canonicalKey": "example.invalid/team/sample"},
}

FULL_ROW = {
    "threadId": "thread-worker", "title": "Sample", "link": "[Sample](t3-thread://v2/env/thread-worker)",
    "projectId": "project-1", "status": "completed", "createdBy": "agent", "creationSource": "mcp",
    "latestRunId": "run-1", "settled": True, "snoozed": False,
    "settledAt": STAMP, "snoozedUntil": None, "pinned": False, "blockedOnThreadWait": False,
    "waitingForInput": False, "pendingBackgroundTasks": [], "parentThreadId": None,
    "relationshipToParent": None, "itemCount": 9, "createdAt": STAMP, "updatedAt": STAMP,
}
COMPACT_ROW = {
    "threadId": "thread-worker", "title": "Sample", "link": "[Sample](t3-thread://v2/env/thread-worker)",
    "status": "completed", "createdBy": "agent", "creationSource": "mcp", "settledAt": STAMP,
    "snoozedUntil": None, "itemCount": 9, "createdAt": STAMP, "updatedAt": STAMP,
}
FULL_PAGE = {
    "projectId": "project-1", "currentThreadId": "thread-lead", "threads": [FULL_ROW],
    "nextCursor": None, "total": 1,
}
COMPACT_PAGE = {
    "projectId": "project-1", "currentThreadId": "thread-lead", "threads": [COMPACT_ROW],
    "nextCursor": None, "total": 1,
}
FULL_HEADER = {
    "threadId": "thread-worker", "title": "Sample", "link": "[Sample](t3-thread://v2/env/thread-worker)",
    "projectId": "project-1", "status": "completed", "archived": False, "settled": True,
    "settledAt": STAMP, "snoozed": False, "snoozedUntil": None, "latestRunId": "run-1",
    "activeRunId": None, "runCount": 1, "itemCount": 9, "pendingRequestCount": 0,
    "branch": "feat/sample", "worktreePath": "/tmp/worker", "parentThreadId": None, "relationshipToParent": None,
}
REDUCED_HEADER = {
    "threadId": "thread-worker", "title": "Sample", "link": "[Sample](t3-thread://v2/env/thread-worker)",
}

FULL_HUMAN = {
    "position": 0, "itemId": "human-1", "runId": "run-1", "type": "user_message", "updatedAt": STAMP,
    "visibility": "local", "sourceThreadId": "thread-worker", "status": "completed", "text": "Proceed",
    "messageId": "message-1", "createdBy": "user", "creationSource": "web", "title": None, "textTruncated": False,
}
COMPACT_HUMAN = {
    "position": 0, "itemId": "human-1", "runId": "run-1", "type": "user_message", "updatedAt": STAMP,
    "text": "Proceed", "messageId": "message-1", "createdBy": "user", "creationSource": "web",
}
FULL_AGENT = {
    "position": 1, "itemId": "agent-1", "runId": "run-1", "type": "user_message", "updatedAt": STAMP,
    "visibility": "local", "sourceThreadId": "thread-worker", "status": "completed", "text": "Launch",
    "messageId": "message-2", "createdBy": "agent", "creationSource": "mcp", "senderThreadId": "thread-lead",
    "title": None, "textTruncated": False,
}
COMPACT_AGENT = {
    "position": 1, "itemId": "agent-1", "runId": "run-1", "type": "user_message", "updatedAt": STAMP,
    "text": "Launch", "messageId": "message-2", "createdBy": "agent", "creationSource": "mcp",
    "senderThreadId": "thread-lead",
}
FULL_ASSISTANT = {
    "position": 2, "itemId": "assistant-1", "runId": "run-1", "type": "assistant_message", "updatedAt": STAMP,
    "visibility": "local", "sourceThreadId": "thread-worker", "status": "completed", "text": "Done",
    "messageId": None, "createdBy": "agent", "creationSource": "provider", "title": None, "textTruncated": False,
}
COMPACT_ASSISTANT = {
    "position": 2, "itemId": "assistant-1", "runId": "run-1", "type": "assistant_message", "updatedAt": STAMP,
    "text": "Done", "createdBy": "agent", "creationSource": "provider",
}


def omit_defaults(source, defaults):
    result = deepcopy(source)
    for key, value in defaults.items():
        if key in result and type(result[key]) is type(value) and result[key] == value:
            del result[key]
    return result


def compact_project(row):
    result = omit_defaults(row, {"archivedAt": None, "pinnedAt": None, "trackedFolders": []})
    keys = ("id", "title", "workspaceRoot", "archivedAt", "pinnedAt", "trackedFolders")
    compact = {key: result[key] for key in keys if key in result}
    if result.get("repositoryIdentity") is not None:
        compact["repositoryIdentity"] = {"canonicalKey": result["repositoryIdentity"]["canonicalKey"]}
    return compact


def compact_projects(chain):
    return [dict(entry, page=dict(entry["page"], projects=[compact_project(row)
                for row in entry["page"]["projects"]])) if "page" in entry else deepcopy(entry) for entry in chain]


def full_listing_row(row):
    result = deepcopy(row)
    result.setdefault("snoozedUntil", None)
    result.setdefault("snoozed", False)
    result["settledAt"] = (result.get("settledAt") or STAMP) if result.get("settled") else None
    if result.pop("archived", False):
        result.setdefault("archivedAt", STAMP)
    return result


def compact_row(row, project):
    result = omit_defaults(row, {
        **({"projectId": project} if project is not None else {}),
        "pinned": False, "waitingForInput": False, "blockedOnThreadWait": False, "group": None,
        "pendingBackgroundTasks": [], "parentThreadId": None, "relationshipToParent": None,
        "pullRequests": [], "pullRequestCount": 0, "openPullRequestCount": 0, "linkedPullRequest": None,
        "interactionMode": "default",
    })
    for key in ("settled", "snoozed", "latestRunId"):
        result.pop(key, None)
    return result


def compact_page(page):
    return dict(page, threads=[compact_row(row, page.get("projectId")) for row in page["threads"]])


def reduced_header(header):
    thread = header["threadId"]
    return {"threadId": thread, "title": header["title"],
            "link": header.get("link") or f"[Sample](t3-thread://v2/sample-environment/{thread})"}


def compact_item(item, thread):
    prepared = omit_defaults(item, dict.fromkeys(("title", "messageId", "createdBy", "creationSource"), ""))
    return omit_defaults(prepared, {
        "visibility": "local", "sourceThreadId": thread, "status": "completed", "title": None,
        "messageId": None, "createdBy": None, "creationSource": None, "textTruncated": False,
    })


def read_page(page, *, compact=False, reduced=False, change=None):
    result = deepcopy(page)
    header = result["thread"]
    if header.get("settled") is False:
        header["settledAt"] = None
    if reduced:
        result["thread"] = reduced_header(header)
    if compact:
        result["items"] = [compact_item(item, header["threadId"]) for item in result["items"]]
    if change:
        change(result)
    return result


BAD_HUMAN = {
    "inherited": {"visibility": "inherited"}, "foreign": {"sourceThreadId": "foreign-thread"},
    "sender": {"senderThreadId": "foreign-thread"}, "no author": {"createdBy": None},
    "visibility type": {"visibility": []}, "source type": {"sourceThreadId": 1},
    "sender type": {"senderThreadId": True}, "author type": {"createdBy": {}},
    "cut flag type": {"textTruncated": "false"}, "cut": {"textTruncated": True},
    "offset": {"nextTextOffset": 9}, "null offset": {"nextTextOffset": None},
}


class SampleChecks:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from unittest import TestCase

        check = TestCase()
        check.assertEqual(compact_project(FULL_PROJECT), COMPACT_PROJECT)
        check.assertEqual(compact_row(FULL_ROW, "project-1"), COMPACT_ROW)
        check.assertEqual(compact_page(FULL_PAGE), COMPACT_PAGE)
        check.assertEqual(read_page({"thread": FULL_HEADER, "items": []}, compact=True)["thread"], FULL_HEADER)
        check.assertEqual(reduced_header(FULL_HEADER), REDUCED_HEADER)
        for full, compact in ((FULL_HUMAN, COMPACT_HUMAN), (FULL_AGENT, COMPACT_AGENT),
                              (FULL_ASSISTANT, COMPACT_ASSISTANT)):
            check.assertEqual(compact_item(full, "thread-worker"), compact)
