# T3 sidebar layout

`scripts/t3-sidebar.py` reads Project Group records and saved host results, then prints the host calls to make. It never
calls the host, writes a file or takes a lock. A failed sidebar call never changes a command status, receipt or merge.

## 1. Command contract

Every command prints one JSON object and exits 0. An evidence problem gives no unsafe call, one or more `reasons` codes
and one short `note`. Wrong usage exits 2 with a message on stderr. Run each command in the repository that owns the
records.

`place`, `stage`, `pin`, `archive-worker` and `archive-check` print:

```json
{"calls": [{"tool": "t3_thread_group", "args": {"action": "ungroup", "threadId": "…"}}], "reasons": [], "note": null}
```

Execute `calls` in order and stop at the first failure. `reasons` lists every failed condition that could be checked, so
a caller tests for membership and not for equality. `note` is `null` or one line without tokens or paths.

| Call | Arguments |
| --- | --- |
| Group | `t3_thread_group` with `action: "group"`, `threadId` and `group` exactly as `sidebar/layout.py` defines it |
| Ungroup | `t3_thread_group` with `action: "ungroup"` and `threadId` |
| Pin, archive, unarchive | `t3_thread_organize` with `action` and `threadId` |
| Settle | `t3_thread_organize` with `{"action": "settle"}` only |

A call for a thread in another environment also carries `environmentId`. A local call never does.

### Input files

- **Environment.** The local machine is always written `local`. A linked machine uses its environment ID. In a record,
  `local`, an empty value and the group's own `environment` all mean `local`.
- **Read** (`--read`, `--before`, `--after`): the saved result of `t3 thread show --json` or `t3_thread_read`. Both have a
  `thread` object.
- **Listing** (`--listing`): the array from `t3 thread list --json`, one `t3_thread_list` page, or an envelope. An array
  or page belongs to the environment of the thread that the command names. `--listing` repeats, and rows are merged. A
  missing or malformed file counts as no listing.
- **Envelope** (output of `envelope`, input of `tidy --threads`):
  `{"version": 1, "environmentId": E, "projectId": P, "complete": bool, "threads": [row]}`. A row keeps `threadId`,
  `projectId`, `title`, `status`, `settled`, `pinned`, `group`, `latestRunId`, `waitingForInput`,
  `pendingBackgroundTasks` and `relationshipToParent`. Standard input is a CLI array, one MCP page or an array of MCP
  pages. An array of threads is complete. Pages are complete when the last `nextCursor` is null, every page reports the same
  `total`, and they hold exactly `total` distinct threads. A row of another project makes the envelope incomplete.
- **Inventory** (`--inventory`, one file per environment):
  `{"environmentId": E, "projects": [{"id": P, "workspaceRoot": DIR}], "complete": bool, "linkedEnvironments": [E2]}`.
  Exactly one file is for `local`. Only that file needs `linkedEnvironments`.

`CONFIRM` below means `--confirm-group ID --plan PLAN --inventory FILE...`, with envelopes as `--listing`. The three
options are required together. `PLAN` is the saved `tidy` output that the user saw.

### Commands

| Command | Behavior |
| --- | --- |
| `place --thread T [--group G] [--environment E] [--listing FILE]... [--launched-by L] [--repo R]... [CONFIRM]` | Moves a Dispatcher or Worker to the background group |
| `stage --thread T` | Always one group call for T |
| `pin --thread T [--group G] [--listing FILE]... [--repo R]... [CONFIRM]` | `ungroup` when allowed, then `pin` unless the listing shows the pin |
| `idle --group G --dispatcher D --epoch N` | See below |
| `archive-worker --group G --task T --thread W --read FILE --listing FILE [--repo R]...` | One archive call or none |
| `archive-check --thread W [--environment E] --before FILE --after FILE` | One unarchive call or none |
| `envelope --environment E --project P` | Prints an envelope |
| `tidy --inventory FILE... --threads FILE... [--done PLAN]... [--limit N]` | See below |

`--repo` names another repository whose records are also read. In `place` and `pin` it only identifies group members.

| Code | Meaning |
| --- | --- |
| `already_placed` | Nothing to do |
| `listing_unavailable` | No usable listing. `place` still returns `group`, and `pin` still returns `pin` |
| `thread_not_listed`, `listing_conflict` | The listing lacks the thread, or has two different rows for it |
| `not_recorded` | With `--group`: T has no matching role in that group |
| `recorded_coordinator` | `place` was asked to move a recorded Coordinator |
| `recorded_background_role` | `pin` was asked to pin a recorded Dispatcher or Worker |
| `not_active_lead` | `pin` for a former lead or a closed group; at most an `ungroup` from the background group |
| `cannot_leave_group` | T stays in its present sidebar group. `pin` still returns `pin` if needed |
| `confirmation_invalid` | `CONFIRM` was passed and its check failed. No `ungroup` |
| `role_conflict` | The records give the thread conflicting roles |
| `records_unreadable` | A record in this repository is unreadable |
| `unknown_group` | No such Project Group |

`idle` prints `{"settle": bool, "openWork": [{"kind", "id", "detail"}], "calls": [], "reasons": [], "note": null}`.
`calls` holds the settle call only when `settle` is true. Kinds are `command`, `decision`, `task`, `remote_recheck`,
`continuation_check`, `cleanup`, `refresh`, `unreadable` and `drift`. For `drift`, `id` is the drift code. Reasons are `open_work`,
`not_active_dispatcher`, `stale_epoch`, `group_closed` and `unknown_group`.

`archive-worker` reasons are `thread_mismatch`, `already_archived`, `not_settled`, `busy`, `incomplete_evidence`,
`newer_run`, `worktree_mismatch`, `in_other_group`, `thread_not_listed`, `listing_conflict`, `listing_unavailable`,
`unknown_group`, `not_recorded`, `records_unreadable`, `task_open`, `cleanup_unconfirmed`, `binding_mismatch`,
`open_decision`, `open_command`, `role_conflict`, `orphan_record` and `foreign_reference`. `busy` covers the status, an active run, a
pending request, waiting for input and background tasks. For an archived Worker, `newer_run` is added when its last run is
not the cleanup run, or when `runCount` is higher than the ordinal at the end of `cleanupRunId`.

`archive-check` reasons are `new_run` (with the unarchive call), `not_archived`, `thread_mismatch` and
`incomplete_evidence`.

### Tidy plan

```json
{
  "version": 1,
  "counts": {"pin": 1, "move": 2, "archive": 0},
  "remaining": 0,
  "coverage": {"complete": true, "missing": []},
  "items": [{"kind": "move", "threadId": "…", "title": "…", "environmentId": "local", "projectId": "…",
             "cwd": "…", "args": ["place", "--thread", "…"], "listings": [{"environmentId": "local", "projectId": "…"}]}],
  "confirm": [{"environmentId": "local", "groupId": "…", "name": "…",
               "members": [{"threadId": "…", "title": "…", "role": "worker"}], "items": []}],
  "leaves": [{"environmentId": "local", "groupId": "…", "name": "…", "threads": ["…"]}],
  "skipped": [{"threadId": "…", "title": "…", "environmentId": "local", "reasons": ["…"]}],
  "unreadable": [{"cwd": "…", "file": "…"}]
}
```

- `kind` is `pin`, `move` or `archive`. `args` are the arguments of `t3-sidebar.py` without evidence files, run in `cwd`.
  `listings` names the listings to save just before the call.
- `items` need no confirmation. An item in `confirm[].items` may take its thread out of that sidebar group only after the
  user agrees. Add `CONFIRM` to it then. Without agreement, run only its `pin` items, without `CONFIRM`.
- Roles are `coordinator`, `former_coordinator`, `dispatcher`, `retired_dispatcher` and `worker`.
- `counts` covers all work that is left, before `--limit`. Archive items appear only when no pin or move is left, in
  `items` or `confirm`. Until then only `counts.archive` shows them.
- `--done` leaves out every item that an earlier plan contained, by thread, environment and phase. Pin and move are one
  phase, and archive is the other.
- `--limit` counts items, `items` first. A `confirm` group is never split. `remaining` is the number left out.
- `skipped` uses the codes above and `subagent`, `settled_by_user`, `unrecorded_in_background`,
  `incomplete_coverage` and `unrelated_member`. A thread that needs nothing is not listed.
- `coverage.missing` holds `{"environmentId", "projectId"}`, with a null project for a missing inventory.
