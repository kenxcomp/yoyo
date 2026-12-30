# Host schema of T3 Code 0.1.17 and 0.1.18

Sources: live 0.1.18 answers on 2026-12-30, and the public host source at the tags `v0.1.17` and `v0.1.18` (`apps/server/src/mcp/OrchestratorMcpService.ts`: `listItemFromShell`, `threadListRowFor`, `threadDetail`, `threadReadPageFor`, `agentReadItem`; `apps/server/src/mcp/toolkits/project/handlers.ts`: `agentProjectRow`). IDs in the samples are invented.

The host applies the short forms only to a caller inside a thread. The CLI and callers outside a thread get the full form also from 0.1.18. Answers of a linked environment are shortened by the machine that forwards them.

## `t3_thread_list` row

| Field | Full form (0.1.17 MCP, CLI of both) | Compact form (0.1.18 in a thread) |
| --- | --- | --- |
| `threadId`, `title`, `link`, `createdBy`, `creationSource`, `status`, `itemCount`, `createdAt`, `updatedAt` | present | present |
| `projectId` | present | omitted when equal to the page's `projectId`; present with `allProjects` (page `projectId` is null) |
| `latestRunId` | text or null | never |
| `settled`, `snoozed` | boolean | never |
| `settledAt`, `snoozedUntil` | null or time | null or time, always present |
| `pinned`, `waitingForInput`, `blockedOnThreadWait` | boolean | `true` or omitted |
| `pendingBackgroundTasks` | list | non-empty list or omitted |
| `parentThreadId`, `relationshipToParent` | text or null | text or omitted |
| `group` | object or omitted | object or omitted |
| `archivedAt` | 0.1.18: time or omitted. 0.1.17: not sent | time or omitted |

`settledAt` is a time only while the thread is settled, and null for a settled thread whose time is unknown. In 280 live CLI rows, 255 had `settled: true` with a time and 25 `settled: false` with null.

Compact sample of an idle Worker in a single-project page:

```json
{"projectId": "project-1", "currentThreadId": "thread-lead", "threads": [
  {"threadId": "thread-worker", "title": "Sample", "link": "[Sample](t3-thread://v2/env/thread-worker)",
   "createdBy": "agent", "creationSource": "mcp", "status": "completed", "providerInstanceId": "sample",
   "model": "sample", "runtimeMode": "full-access", "settledAt": "2026-01-01T00:00:00.000Z", "snoozedUntil": null,
   "itemCount": 9, "createdAt": "2026-01-01T00:00:00.000Z", "updatedAt": "2026-01-01T00:00:00.000Z"}],
 "nextCursor": null, "total": 1}
```

## `t3_thread_read`

The `thread` object is complete on the first page: a read without position, with `beforePosition` at or above the item count, with `afterPosition: -1`, or a forward read that reaches the end. It then has explicit `status`, `latestRunId`, `activeRunId`, `branch`, `worktreePath`, `parentThreadId`, `relationshipToParent`, `runCount`, `itemCount`, `pendingRequestCount`, `archived`, `settled`, `settledAt`, `snoozed` and `snoozedUntil`. `pinned` (`true`), `group`, `blockedOnThreadWait` (`true`), `pendingBackgroundTasks` (non-empty) and the pull request fields appear only when set, in both versions. `archivedAt` and `waitingForInput` never appear.

On any other page (older pages with `beforePosition`, `itemId`, a forward read that stops early) 0.1.18 sends only `{"threadId", "title", "link"}`. 0.1.17 sends the complete object on every page.

| Item field | Full form | Compact form |
| --- | --- | --- |
| `position`, `itemId`, `runId`, `type`, `updatedAt` | present | present |
| `visibility` | text | omitted when `local` |
| `sourceThreadId` | text | omitted when it is the read thread |
| `status` | text | omitted when `completed` |
| `text` | text or null | present, except for command items that send `commandInput`/`commandOutput` |
| `messageId`, `createdBy`, `creationSource`, `title` | text or null | omitted when null or empty |
| `textTruncated` | boolean | `true` or omitted |
| `nextTextOffset` | only with a cut text | only with a cut text |
| `senderThreadId` | only when there is a sender | only when there is a sender |

`recentRuns`, `nextPosition`, `hasMore` and `earlierPosition` are the same in both forms.

## `t3_project_list` row

| Field | Full form | Compact form |
| --- | --- | --- |
| `id`, `title`, `workspaceRoot` | present | present |
| `repositoryIdentity` | object or null | `{"canonicalKey"}` or omitted |
| `archivedAt`, `pinnedAt` | null or time | time or omitted |
| `deletedAt` | null or time | never; the host lists no deleted project |
| `trackedFolders` | list | non-empty list or omitted |
| other project settings | present | never |

## Readers in this repository

| Reader | Input | Breaks on compact input because |
| --- | --- | --- |
| `crossrepo/host.py` `_check_project`, `_read_pages` (also used by `nativebridge/contexts.py`) | project pages | demands `archivedAt` and `deletedAt` |
| `crossrepo/host.py` `Reads.thread` | thread object | works on a first page |
| `crossrepo/guard.py` `_check_binding` | all pages of a read | demands `projectId` and `worktreePath` on later pages |
| `retirement/messages.py` | items | `is_cut`, `human_failure` |
| `kerrigan/replies.py` `check_message`, `inquiry/answering.py` `_running`, `inquiry/asking.py` `_answers` | items | `visibility`, `sourceThreadId` |
| `communication/lead_evidence.py` `launched_thread` | items | `textTruncated` |
| `communication/lead_evidence.py` `listed`, `lead_followup.py` `_archive`, `_archive_failure`, pin check | rows | `pinned`, `waitingForInput`, `pendingBackgroundTasks` |
| `sidebar/observations.py` `parse_row`, `make_envelope` | rows, pages | null fields, `projectId` |
| `sidebar/archive.py`, `sidebar/tidy.py`, `sidebar/placement.py` | canonical rows | `latestRunId`, null fields |
| `retirement/listings.py`, `retirement/facts.py` | rows, pages | `projectId`, `hasGroup`, `latestRunId`, null fields |
| `inquiry/gates.py` | rows of `retirement/listings.py` | null fields |
| `autonomous/pr_evidence.py`, `retirement/evidence.py`, `wip/evidence.py`, `communication/lead_turns.py` | thread object | nothing on a first page; must refuse a reduced object |
