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
  `local`, an empty value and the group's own `environment` all mean `local`. The thread of a `t3-flow-v1` record is always
  local, and its host environment means `local` for its own task only.
- **Read** (`--read`, `--before`, `--after`): the saved result of `t3 thread show --json` or `t3_thread_read`. Both have a
  `thread` object.
- **Listing** (`--listing`): the array from `t3 thread list --json`, one `t3_thread_list` page, an array of such
  pages, or an envelope. An array or page belongs to the environment of the thread that the command names. `--listing`
  repeats, and rows are merged. A missing file, or a malformed one that names no thread, counts as no listing.
- **Compact rows.** Inside a thread, T3 Code 0.1.18 leaves out of a `t3_thread_list` row every field with its default
  value. A row with `status`, `settledAt` and `snoozedUntil`, without `settled`, `snoozed` and `latestRunId`, and
  without any field at its default value is read as such a row: it is settled when `settledAt` is a time, and an absent
  `pinned`, `waitingForInput`, `pendingBackgroundTasks` or `projectId` means false, none or the project of the page. In
  every other row an absent field stays unknown. No compact row shows the latest run. `t3 thread list --json` gives
  complete rows, also inside a thread.
- **Refused files.** A wrong type, or a flag that is false beside the time of its state, makes the whole file unusable.
  Each thread that such a file names then gives `listing_conflict`, whatever another file shows and in whatever order.
  Collect the listing again.
- **Envelope** (output of `envelope`, input of `tidy --threads`):
  `{"version": 1, "environmentId": E, "projectId": P, "complete": bool, "threads": [row]}`.
  A row keeps `threadId`, `projectId`, `title`, `status`, `settled`, `pinned`, `group`, `latestRunId`,
  `waitingForInput`, `pendingBackgroundTasks`, `relationshipToParent` and `archived`, which is true when the row shows
  an archive and null otherwise. The optional `refusedThreads` lists the thread IDs of an input that could not be used.
  Then `threads` is empty and `complete` is false. Standard input is a CLI array, one MCP page or an array of MCP
  pages. An array of threads is complete. Pages are complete when the last `nextCursor` is null, every page reports the
  same `total`, and they hold exactly `total` distinct threads. A row of another project makes the envelope incomplete.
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
| `thread_not_listed`, `listing_conflict` | The listing lacks the thread, or has two different rows for it or a refused file names it |
| `already_archived` | The listing shows the thread as archived. No call |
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
`continuation_check`, `cleanup`, `refresh`, `unreadable` and `drift`. A marker that is present but empty or damaged
counts as open. For `drift`, `id` is the drift code. Reasons are `open_work`,
`not_active_dispatcher`, `stale_epoch`, `group_closed` and `unknown_group`.

`archive-worker` reasons are `thread_mismatch`, `already_archived`, `not_settled`, `busy`, `incomplete_evidence`,
`newer_run`, `worktree_mismatch`, `in_other_group`, `thread_not_listed`, `listing_conflict`, `listing_unavailable`,
`unknown_group`, `not_recorded`, `records_unreadable`, `task_open`, `cleanup_unconfirmed`, `binding_mismatch`,
`open_decision`, `open_command`, `role_conflict`, `orphan_record` and `foreign_reference`. `busy` covers the status, an active run, a
pending request, waiting for input and background tasks. For an archived Worker, `newer_run` is added when its last run is
not the cleanup run, or when `runCount` is higher than the ordinal at the end of `cleanupRunId`. A lower `runCount` is valid and
proves nothing.

The settlement of a task closes its held commands, open decisions and unconsumed publications
([communication](communication.md#settlement-closes-the-leftovers-of-a-task)), so `idle`, `archive-worker` and `tidy` no longer see
them. What an older version left open, or what arrives later, still blocks here as `open_command` or `open_decision`. Only a
confirmed [Coordinator retirement](coordinator-cleanup.md) can accept it.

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
  `incomplete_coverage`, `unrelated_member` and `latest_run_unproven`. A thread that needs nothing is not listed, and
  neither is one that the listing shows as archived.
- `latest_run_unproven` is the last reason of a cleaned Worker whose row does not show its latest run. It may hide newer
  work, so tidy plans no archive and no move that only prepares one. See section 6.
- `coverage.missing` holds `{"environmentId", "projectId"}`, with a null project for a missing inventory and for an
  environment with a refused thread, because its sidebar group is unknown.

## 2. Shared steps

```bash
SIDEBAR="$PLUGIN_ROOT/scripts/t3-sidebar.py"
LIST="$(mktemp)"   # outside the checkout
t3 thread list --project "$PROJECT_ID" --json > "$LIST"
```

- Save listings to private temporary files. Never print them into the conversation. Remove them after the run.
- Without the `t3` CLI, or for another machine, save the `t3_thread_list` and `t3_thread_read` results instead, with that
  machine's `environmentId`.
- Always save a new listing just before a command. Do not reuse one from an earlier step.
- On a failed host call, report one short note and continue with the workflow. The "Thread groups" setting may be off.
  Never launch a thread again because its placement failed.
- Never write the background group's ID by hand. Use the `calls` output.

## 3. Coordinator

Before launching a Dispatcher, and only then:

```bash
python3 -B "$SIDEBAR" stage --thread "$CURRENT_THREAD_ID"
```

A loose Coordinator enters the background group for a moment, so T3 adds the new Dispatcher there and creates no other
group. If the host refuses because the Coordinator is in another group, continue with the launch.

After `bind-dispatcher`, and on every entry, re-entry and takeover, save a listing and run:

```bash
python3 -B "$SIDEBAR" pin --group "$GROUP_ID" --thread "$CURRENT_THREAD_ID" --listing "$LIST"
python3 -B "$SIDEBAR" place --group "$GROUP_ID" --thread "$DISPATCHER_THREAD_ID" --listing "$LIST" \
  --launched-by "$CURRENT_THREAD_ID"   # --launched-by only right after the launch
```

On `cannot_leave_group`, tell the user once that the tidy flow (section 6) can take the Coordinator out of its group.

A `non-shared-legacy` Coordinator launches Workers itself. It runs `stage`, launches, records the launch as before, runs
`place` for the Worker without `--group` and with `--launched-by`, then `pin` without `--group` for itself. It also runs
that `pin` each time it enters legacy mode.

## 4. Dispatcher

- **Before the first launch in a turn:** `place --group "$GROUP_ID" --thread "$DISPATCHER_THREAD_ID" --listing "$LIST"`.
- **After each Worker launch**, once it is durably recorded (`bind`, `group task-state` or `group remote-state`): the same
  command for the Worker with `--launched-by "$DISPATCHER_THREAD_ID"`. Add `--environment` for a remote Worker. For a Worker
  in another local repository ([cross-repo dispatch](cross-repo.md)), run the command in this group's repository and save the
  listing of the Worker's own project.
- **As the last step of every turn:** `idle --group "$GROUP_ID" --dispatcher "$DISPATCHER_THREAD_ID" --epoch "$EPOCH"`.
  Execute its call only when `settle` is true. A later message wakes the thread again, so a settled Dispatcher is not a
  dead one and never a reason to rotate.

## 5. Archive a cleaned Worker

Run this after `settle-cleanup --confirm-organized`, or at once when `freeze-cleanup` returns `cleanupIntent.settled: true`
on recovery. In that case send nothing, bind nothing and do not settle again.

1. In one shell command, save the thread and the listing, and run the guard:

   ```bash
   t3 thread show "$WORKER_THREAD_ID" --json > "$BEFORE" && t3 thread list --project "$PROJECT_ID" --json > "$LIST" &&
   python3 -B "$SIDEBAR" archive-worker --group "$GROUP_ID" --task "$TASK_ID" --thread "$WORKER_THREAD_ID" \
     --read "$BEFORE" --listing "$LIST"
   ```

   For a Worker on a linked machine, save `t3_thread_read` and `t3_thread_list` with its `environmentId` instead, then run
   the same guard. It takes the environment from the records.
2. If it returns a call, make it the next host call.
3. Only if that call succeeded, save the thread to `$AFTER` and run
   `archive-check --thread "$WORKER_THREAD_ID" --before "$BEFORE" --after "$AFTER"`. If the archive call carried an
   `environmentId`, read the thread there and add `--environment` with that same ID. Otherwise `unarchive` would go to this
   machine. If it returns `unarchive`, execute it and report that the last message to this Worker was cancelled and must be
   sent again.

`archive_deferred` means that `$t3-coordinator-cleanup` submitted this `task.settle` and archives the Worker itself. Run
`group complete` as usual and make no archive call. The reason ends with the command: after it, `archive-worker` and tidy
follow the ordinary rules.

Never retry a refused archive in the same turn. A Dispatcher that is executing `task.settle` then runs `group complete`
for it, whatever the archive returned. Tidy never completes a command.

Limits:

- T3 has no conditional archive. A message accepted between the read and the archive is cancelled. Step 3 finds it. If the
  turn also stops before step 3, `archive-worker` reports it on recovery with `newer_run` and changes nothing.
- A group command in another repository that names an archived Worker is refused with `thread_not_sendable`. Use
  `unarchive` to restore the Worker.
- Archiving also archives the Worker's side chats. `unarchive` restores them.

A Dispatcher or Coordinator is archived only by [`$t3-coordinator-cleanup`](coordinator-cleanup.md), after the user confirmed
the retirement of the whole Coordinator. There is one exception: after a confirmed
[rotation of the lead](lead-rotation.md) the new lead archives the former one as the last step of
`group lead-rotate status`. The former lead must be idle, unpinned and without another role, and everything else must have
moved first. Like a Worker it need not be alone in its sidebar group, and unlike a Worker it need not be settled. The same
comparison as in `archive-check` runs after the call, also in a later turn. A cancelled message leads to `unarchive` or to a
question to the user.

## 6. Tidy existing threads

Only on the user's request, in the Coordinator. It can be repeated at any time.

1. **Collect.** Write one inventory file per environment from `t3_project_list` (all pages) and `t3_environment_links`.
   For each project save an envelope:
   `t3 thread list --project "$P" --json | python3 -B "$SIDEBAR" envelope --environment local --project "$P" > "$FILE"`.
   For a linked machine pipe an array of all its `t3_thread_list` pages instead.
2. **Plan.** Run `tidy` and save its output. Show the user the counts for pin, move and archive, the groups in `leaves`,
   the threads in `skipped` with their reasons, and missing coverage. List each `confirm` group by name with its members,
   say that these threads would leave it, and ask for each group.
3. **Execute** after the user agrees, in the order of the plan. For each item change to its `cwd`, save the listings it
   names, and run its `args` with `--listing`. For an item of a group that the user confirmed, save a new inventory and new
   envelopes for everything in it, and add `CONFIRM`. Then execute the returned calls. If `ungroup` fails, skip the rest
   of that item. For an `archive` item follow the three steps of section 5, with the item's `args` as the arguments of
   `archive-worker`, so that its `--repo` options are kept. Leave any open `task.settle` command to its Dispatcher.
4. **Repeat** from step 1 with `--done` for every earlier plan of this run. Stop when `items` and `confirm` are empty.
   Report each failure once. Threads that failed are tried again in a later run without `--done`.

A settled, cleaned Worker with `latest_run_unproven` has three ways:

- On this machine save the listing with `t3 thread list --json`, which shows the run. Tidy then keeps its whole plan.
- A Worker of a linked machine outside every other sidebar group needs only `archive-worker` with a fresh, complete read
  (section 5).
- In another sidebar group it must leave that group first. `place` does this with a compact listing only when a member
  stays there. Otherwise the group is emptied only through the confirmation of a tidy plan with complete listings, made
  on the Worker's own machine. The user's agreement in the chat does not replace it. Without it the Worker stays, and
  you report `cannot_leave_group`.

A compact row shows a settled thread without a stored time as unsettled. Only the import of old threads leaves that
state, never the settle call. Tidy can then offer a pin or move that a complete row would skip, but never an archive.

Tidy never touches a thread without a workflow record. Such threads in the background group are listed by title for the
user to drag out.
