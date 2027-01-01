# Coordinator retirement

`scripts/t3-coordinator-cleanup.py` checks one Coordinator and everything it owns, and then returns one action at a time.
It never calls T3, Git write commands or workflow commands itself. The only file it writes is its private ledger. The
skill `$t3-coordinator-cleanup` runs the returned actions.

Run every command inside the Coordinator's repository. Each command prints one JSON object on one line and exits 0, also
for evidence problems. Wrong usage exits 2 with a message on stderr. No output holds a message body, a bind header or a
token.

## 1. Commands

| Command | Effect |
| --- | --- |
| `scope --thread T [--targets FILE]` | Owned set or refusal, a new collection and the exact evidence requests |
| `collect --thread T --dir D [--targets FILE]` | Fills the evidence directory D from local reads and saved host results |
| `preflight --thread T --evidence D [--targets FILE] [--accept CODE:SUBJECT]...` | Blockers, Dry-Run, digest and confirmation code |
| `confirm --thread T --plan DIGEST --evidence D [--targets FILE] [--accept CODE:SUBJECT]...` | Rebuilds the plan, checks the user's reply and stores the confirmation |
| `next --thread T --evidence D [--result ok\|refused]` | Verifies the outstanding step, then returns one action, `wait`, `halt` or `done` |
| `status --thread T` | Stored phase, without evidence |
| `check-inputs --expect DIGEST` | Run by a Worker in its own worktree before it deletes anything |

`--targets` names the choice which worktrees and branches of the Workers may be deleted. Section 8 describes what it adds. Without it
they all stay.

### `scope`

```json
{"status": "ok", "threadId": "…", "reasons": [],
 "collection": {"version": 1, "id": "<32 hex>", "startedAt": "<UTC, ISO 8601 with milliseconds and Z>", "threadId": "…"},
 "owned": {"groups": [{"groupId": "…", "status": "active"}],
           "workers": [{"threadId": "…", "environmentId": "local", "tasks": ["<groupId>/<taskId>"], "worktree": "…"}],
           "dispatchers": [{"threadId": "…", "groupId": "…", "active": true}]},
 "unproven": [{"threadId": "…", "record": "<groupId>", "reason": "unproven_carried_over"}],
 "requests": []}
```

- `status` is `ok`, `blocked` (the role is known but a record is damaged, contradictory or shared) or `refused`.
- `refused` returns an empty `owned`, `unproven` and `requests`, and a null `collection`. Reasons are `not_a_repository`,
  `unknown_thread`, `not_a_coordinator` (only a former lead, Dispatcher, Worker or orphan), `role_conflict` and
  `role_unreadable`.
- A version 1 task has no group. Its item name is `v1/<taskId>`.

### `preflight`

```json
{"verdict": "clean", "reasons": [], "digest": "<64 hex>", "code": "retire-<first 10 hex of the digest>",
 "blockers": [], "accepted": [], "mustInclude": [],
 "dryRun": {"threads": [], "actions": [], "stays": [], "notChecked": ["other_repositories", "idle_children"]}}
```

- `verdict` is `clean`, `blocked` or `refused`. `digest` and `code` are null unless it is `clean`.
- A blocker has `code`, `subject`, `record`, `evidence`, `explanation`, `nextSteps` (a list that is never empty) and
  `decisions` (the allowed decisions, empty for fix-only). `accepted` holds the accepted blockers in the same form with
  the additional field `decision`.
- `mustInclude` is empty unless the verdict is `clean`. It holds the texts that the message with the Dry-Run must show
  unchanged: `code`, the `link` of every thread or its ID without one, every action in order as
  `<number>. <step> <subject>` (for example `1. settle-task g-1/task`), the subject of everything in `stays` and the
  name of every accepted blocker, and `idle_children`. Each text is listed once and must stand by itself: `1. x` in `11. x` does not count.
- `dryRun.threads[]` has `threadId`, `environmentId`, `role` (`coordinator`, `dispatcher`, `retired_dispatcher`,
  `worker`), `link`, `branch`, `prUrl`, `worktree`, `status`, `mergeProof`, `lane` and `notes` (a list of codes). `lane`
  is `grouped`, `direct`, `archive-only`, `none` or, for an accepted `retain`, `retained`. `mergeProof` is `ancestor`,
  `merged_pr`, `exact_content` or null. Notes include `already-archived`, `already-reclaimed`, `cleanup-not-proven`,
  `no_workflow_state`, `simulator_not_checked` and `lost_message_not_checked`.
- `lost_message_not_checked`: the last run number of this Worker is higher than its `runCount`. That is valid, but a
  message that was cancelled before the first read can no longer be found by comparing the two. Equal numbers prove
  nothing either. Changes after the confirmation and during an archive are always found.
- `idle_children` in `notChecked`: a child of the Coordinator that is idle, but has unfinished background tasks or waits
  for input, can be missed when it lives in a project that is not listed or when a listing changed while it was read.
- `dryRun.actions[]` is the exact order: `{"phase": "A", "step": "…", "subject": "…"}`. Steps are listed in section 5.
- `dryRun.stays[]` has `kind` (`worktree`, `branch`, `checkout`, `worker`, `child_worktree`, `ignored_files`, `resource`,
  `unproven_thread`, `item`), `subject` and `reason`. `ignored_files` has the worktree as subject, and its reason names
  the first five paths.

### `confirm`

`{"confirmed": true, "reasons": [], "confirmationId": "…", "digest": "…"}`. Reasons are `plan_changed`, `not_clean`,
`confirmation_missing`, `confirmation_not_human`, `confirmation_queued`, `plan_not_shown`, `run_outstanding`,
`ledger_damaged` and the evidence codes of section 3. Without a confirmation, `confirmationId` is null and no ledger is
written.

### `next`

```json
{"state": "action", "phase": "A", "reason": null, "final": false, "subject": "…", "message": "…",
 "changes": [], "action": {}, "summary": null}
```

- `state` is `action`, `wait`, `halt` or `done`. `action` is null unless `state` is `action`.
- `final: true` means that this confirmation is over. A new preflight and confirmation are needed.
- `changes` names what voided the confirmation, as `{"subject": "…", "field": "…"}`.
- `summary` holds the facts of the final summary for the step `deliver-summary`.

A host action is `{"id": "…", "step": "…", "kind": "host", "tool": "…", "args": {}}`. A command action is
`{"id": "…", "step": "…", "kind": "command", "argv": [], "files": {}}`. Write each entry of `files` as JSON to a private
temporary file and replace the argument `{NAME}` with its path. `argv` holds absolute script paths and runs in the root of
the Coordinator's repository. A message action is
`{"id": "…", "step": "deliver-summary", "kind": "message", "mustInclude": [], "code": "continue-<10 hex>"}`.

Execute the action once, unchanged. Then call `scope` and `collect` again, and `next` with `--result ok` or
`--result refused`. A command counts as refused when it exits with an error. Omit `--result` if no answer was seen, and
for a message action, which has no answer. `next` stores a reported result before it reads the evidence. A later call
without `--result` for the same step uses the stored one, so an evidence problem never loses a refusal.

### `status`

`{"state": "none", "phase": null, "confirmationId": null, "outstanding": null, "halt": null}`. `state` is `none`,
`active`, `halted`, `completed` or `damaged`. `outstanding` is `{"step", "subject", "issuedRunId"}`.

### `check-inputs`

`{"unchanged": true, "digest": "…", "reason": null}`. `reason` is `inputs_changed` or `inputs_unreadable`.

## 2. Evidence directory

```text
D/collection.json        the `collection` object of `scope`
D/<requestId>.json       one evidence file per request
D/raw/<requestId>.json   optional raw host results for `collect`
```

An evidence file:

```json
{"version": 1, "collection": "<id>", "request": "<requestId>", "kind": "thread", "environmentId": "local",
 "subject": "…", "observedAt": "…", "sha256": "<digest of result>", "result": {}}
```

`sha256` is `communication.contracts.digest(result)`. A request in `scope` has `id`, `kind`, `environmentId`, `subject`,
`tool`, `args`, `argv` (the equivalent local command or null) and `for` (the commands that need it).

| Kind | Subject | Result |
| --- | --- | --- |
| `identity` | T | One `t3_thread_list` page. Only `currentThreadId` is used |
| `thread` | thread ID | `t3_thread_read` or `t3 thread show --json`. Only `thread` is used. For a deleted thread the error object of `t3_thread_read` with the code `thread_not_found` |
| `listing` | project ID, or `*` for all projects | The array of `t3 thread list --json`, one `t3_thread_list` page or an array of all pages, subagents included |
| `active_children` | `*` | One `t3_thread_list` page with every thread of all projects whose status is not idle |
| `schedules` | T | `{"tasks": []}` of `list_scheduled_tasks` |
| `pr` | PR URL | One PR object |
| `pr_search` | `<branch>...<base>` | Array of PR objects with exactly this head branch and base, any state. Or an array of every `pull_request_list` page, followed by the `pull_request_read` result of each listed PR with this branch and base |
| `messages` | thread ID | Array of `t3_thread_read` pages of the view `messages`, newest page first |

A PR object is accepted in the `gh` form (`url`, `state`, `baseRefName`, `headRefName`, `headRefOid`) and in the
`pull_request_read` form (`url`, `state`, `baseBranch`, `headBranch`, `headSha`, `repository`). States are compared
without case. The PR must belong to the repository of the `origin` remote.

A `thread_not_found` error is a definite result and no missing evidence. It contradicts a listing that shows the thread
(`evidence_invalid`). `t3 thread show` prints only text for a deleted thread, so `collect` leaves the request in
`missing`. Any other error is no result.

**Listings.** Per environment there is one `listing` for each project that is known for an owned thread. The records name
the first guess: the project of the group, of the flow record and of a frozen cross-repo target. As soon as every thread
read is usable, the `projectId` of the existing, unarchived owned threads decides instead. If a project is unknown, the
environment has the single listing `*`. `scope` shows the first guess. `collect` may therefore ask for another listing
after it has read the threads. A wrong recorded project never blocks by itself. While a confirmation from before
`idle_children` existed is active, its run keeps the single listing `*`, and all its pages must show the same total and as
many threads as that total.

**Listing pages.** The cursor is the offset of the next row. The first page starts at 0, and every page must continue where
the page before it ended. The last page has a null cursor and ends at its own `total`. Totals that differ between the pages
are no failure, because other threads come and go. `evidence_missing`: a pending cursor on the last page, an absent
`nextCursor` or `total`, a page that does not continue the one before it, an earlier page without rows or with a cursor that
is not below its own total, or a last page without rows, unless it is the only page and its total is 0. `evidence_invalid`:
a malformed page or `parentThreadId`, two different rows of one thread, or a row of another project. A single page must have
as many threads as its total.

**Listing rows.** Complete rows and the compact ones of T3 Code 0.1.18 ([sidebar](sidebar.md), "Compact rows") are both
accepted. A row must agree with the read of its thread in the settlement and the status, in the latest run when the row
shows it, and in an archive that the row shows. Otherwise the result is `evidence_invalid`. When a compact row of an
imported thread contradicts its settled read, collect a complete listing with `t3 thread list --json`.

**Hidden sidebar groups.** A row without `group` means that the listing shows no membership. The host leaves the field
out for a thread without a group, and for every thread while "Thread groups" is off. Both count as no other sidebar
group: no `ungroup-worker` is planned, and an outstanding one is done. The host refuses `ungroup` while groups are off,
an archive does not change the stored group, and `unarchive` restores the thread with it.

**`active_children`** is one request per environment with `allProjects`, `includeSubagents`, `limit: 1000` and the
`statuses` `preparing`, `queued`, `starting`, `running` and `waiting`. It must be one complete page with a null cursor and
as many threads as its total. Its rows are used only to find working children of the Coordinator (`coordinator_busy`),
never as proof that an owned thread is listed.

**Collect.** `collect` creates `collection.json` when it is absent or older than the limit, runs the allowlisted local
reads (`t3 thread show`, `gh pr view`, `gh pr list`) and wraps every file in `D/raw`, whose modification
time counts as the observation time. It prints
`{"collection": {}, "written": ["<requestId>"], "missing": [<request>]}`. Save the missing results in `D/raw` and run it
again.

**Message pages.** The first page has `hasMore: false`. Each following page was read with `beforePosition` equal to the
`earlierPosition` of the page before it. The read is complete when the last page has no `earlierPosition`, or when it
reaches a run before the needed window. An item with `textTruncated: true` is complete only outside the window. The window
is:

- for `confirm`: after the message that an earlier confirmation used, the last message of the user and the run that
  showed the Dry-Run. A truncated text in that run does no harm when every text of `mustInclude` is visible anyway.
  Without a message of the user, everything since the start of the active run;
- for a direct Worker cleanup: every run after the Worker's stored run;
- for the summary: the same, from the run that issued it.

## 3. Freshness

Evidence is usable for 15 minutes after `startedAt`. `observedAt` must not be before `startedAt`, nor more than 60 seconds
in the future. Every `next` needs a collection that was not used by an earlier `next`, and that started after the
outstanding step was issued.

`evidence_missing`: no file, an incomplete listing or message read, or a required field is absent. `evidence_stale`: too
old, observed before the collection, or a used collection. `evidence_invalid`: malformed, future-dated, wrong subject,
collection or hash, or two contradictory facts for one subject. In `next` these are a `halt` with `final: false`, and the
stored run is unchanged. The subject of such a blocker is the request ID.

## 4. Blockers

Subjects are thread IDs, `<environmentId>/<threadId>` for a remote thread, `<groupId>/<itemId>` or `v1/<taskId>` for a
record item, a session ID, a schedule ID, a request ID or a record file name.

| Decision | Codes |
| --- | --- |
| none (fix) | `identity_mismatch`, `records_unreadable`, `record_contradiction`, `shared_thread`, `orphan_record`, `worktree_foreign`, `thread_busy`, `coordinator_busy`, `dispatcher_unavailable`, `launch_unbound` (active group), `receipt_unconsumed` (active group, except for a publication of a settled task), `refresh_pending`, `group_drift`, `session_unreadable`, `schedule_unknown`, `schedule_foreign`, `evidence_missing`, `evidence_stale`, `evidence_invalid`, `acceptance_invalid` |
| `retain` | `thread_deleted`, `worktree_dirty`, `worktree_missing`, `worktree_mismatch`, `child_mismatch`, `child_dirty`, `merge_unproven`, `commits_after_merge`, `target_unproven`, `pr_open`, `pr_closed_unmerged`, `stage_unfinished`, `state_missing`, `remote_cleanup_required`, `mixed_cleanup_lanes`, `worker_reached`, `lost_message`, `archived_with_newer_run`, `archived_with_leftovers`, `archived_cleanup_unknown` |
| `abandon-at-close` | `open_command`, `open_task`, `open_decision` (active group) |
| `acknowledge` | `dispatcher_deleted`, `closed_group_item`, `receipt_unconsumed` (closed group, or a publication of a settled task), `launch_unbound` (closed group or version 1), `coordinator_checkout_dirty`, `coordinator_commits_unpushed` |
| `include` | `session_enabled` |

- An acceptance is `CODE:SUBJECT` exactly as the blocker shows it. One that matches no current blocker, or a blocker without
  a decision, gives `acceptance_invalid` with that text as subject.
- `retain` is one decision about a Worker: every `retain` code of a subject must be accepted. It is refused for a busy
  Worker, because `thread_busy` stays a blocker.
- `open_command` has no decision while grouped cleanup remains in its group, except for a leftover of a settled task.
- **Leftovers of a settled task.** A task qualifies when its status is `settled`, its cleanup is settled and proven, nothing
  was left unfinished beside it, and its Worker needs no further cleanup for it. Then a `held` command and an open decision
  can be accepted with `abandon-at-close`, and an unconsumed `pub-*` receipt with `acknowledge`, also in an active group and
  while another task still needs its cleanup. Nothing else becomes acceptable: no command in another status and no
  `result-*`, `cont-*` or `cleanup-*` receipt.
- When every command and decision that reaches a Worker is such a leftover of one of its own tasks and each one is accepted,
  the Worker has no `worker_reached` and is archived in the same run. One other item keeps `worker_reached`. `archive-worker`
  and `tidy` of `scripts/t3-sidebar.py` never accept leftovers.
- An accepted receipt counts only with the content that the plan showed. Another content under the same ID gives
  `plan_changed` in `confirm`. In `next` it gives `confirmation_void` with the field `receipts`, or `late_receipt` after the
  run has closed the group.
- A publication of a settled task is compared with no worktree. So one for an older commit is `receipt_unconsumed` too, in
  an active and in a closed group.
- An abandoned open task with a bound Worker, and any other open item that reaches a planned Worker, need that Worker retained.
  Without it, `worker_reached` stays a blocker for the Worker.
- `open_task` covers an open task and any unfinished work beside a closed status.
- `session_enabled` has the session ID as subject and covers its bound schedule. A schedule that is bound to the
  Coordinator and to no owned session is `schedule_unknown`. The schedule of an enabled owned session that is bound to
  another thread is `schedule_foreign`, with the schedule ID as subject. It is never deleted. The same code marks a
  schedule of another thread that has the ID of an enabled owned session in its title, and, with the session ID as subject,
  an enabled session whose takeover no `patrol-check` has finished: a former lead could still create a schedule. A paused
  schedule is listed and deleted like a running one.
- `worktree_mismatch`: the unarchived Worker is attached to another checkout than its records name.
- `thread_deleted` is a Worker and `dispatcher_deleted` a Dispatcher that the host no longer has. Neither gets a host call.
- `coordinator_checkout_dirty` and `coordinator_commits_unpushed` have the Coordinator's thread ID as subject.

## 5. Steps

| Phase | Step | Action |
| --- | --- | --- |
| A | `settle-task` | `t3-flow.py group submit --file {command} --payload {payload} --lead T --deliver` |
| A | `send-cleanup` | `t3_thread_send` to a Worker of the direct lane |
| A | `settle-worker`, `ungroup-worker`, `archive-worker`, `unarchive-worker` | Host call for the Worker |
| A | `reclaim-targets` | `t3-cleanup-targets.py run --retirement T --action ID`, only with `--targets` (section 8) |
| B | `delete-schedule` | `delete_scheduled_task` |
| B | `disable-session` | `t3-autonomous-state.sh disable` |
| B | `close-group` | `t3-flow.py group close --expect-record DIGEST` |
| C | `archive-dispatcher`, `unarchive-dispatcher` | Host call for the Dispatcher |
| D | `deliver-summary` | Message in the final reply |
| D | `unpin-self`, `archive-self` | Host call without `threadId` |

Action subjects are the thread ID (Worker, Dispatcher, Coordinator), `<groupId>/<taskId>` for `settle-task`, the schedule
ID, the session ID or the group ID.

**Order.** Phase A handles one Worker after the other, sorted by thread ID, and the tasks of a Worker sorted by group
and task ID. Per Worker: `settle-task` per uncleaned task, or `send-cleanup` and then `settle-worker` per task of the
direct lane; `ungroup-worker` only from a sidebar group other than the Background group; then `archive-worker`, and with
selected targets `reclaim-targets` directly after it. An
already cleaned Worker gets `settle-worker` only when it is not settled. Phase B has every `delete-schedule`, then every
`disable-session`, then `close-group` per active group, each sorted by subject. Phase C is sorted by thread ID. Phase D
is `deliver-summary`, `unpin-self` only for a pinned thread, `archive-self`. `unarchive-worker` and
`unarchive-dispatcher` are never planned, so the Dry-Run does not list them. An archived, retained or deleted thread and
a closed group get no step.

**One use.** `confirm` stores the confirmed actions in order, each with its target: for `ungroup-worker` also the ID of
the sidebar group. They are the only authority for `next`. The steps that the facts still ask for must be a subsequence
of the confirmed actions that are still open. A confirmed action that the facts no longer ask for is done, whoever did
it, and never opens again. Any other step voids the confirmation. That covers a thread that the user unarchives,
unsettles, groups or pins again after `next` saw the target state, a Worker in another sidebar group, and a schedule
that appears later. `unpin-self` is compared only when phase D begins, because a tidy between the steps may pin the
Coordinator for a while. The steps `unarchive-worker`, `unarchive-dispatcher` and the `disable-session` after a failed
deletion are never planned and follow only from the step before them.

**Allowed changes.** Besides the results of the steps, the acknowledged terminal milestone of a `settle-task` command
and the run that it starts in the Coordinator are expected. A Worker that somebody else archived meanwhile is accepted
only when it was already cleaned and the archive has the same proof that `archive-worker` needs.

The settlement of a submitted `settle-task` closes the questions of its own task that are still open, also one that was
asked during the cleanup. A decision that became `superseded` with the reason `task-settled` through exactly this command
is expected. Every other change of a decision, and every change of a command that this confirmation did not submit, voids
it.

**Progress of a submitted cleanup.** As long as the command or its terminal milestone is not finished, the answer is
`wait`, and the reason follows from who has work to do:

- `cleanup_running`: the Worker is busy.
- `dispatcher_working`: the Dispatcher is busy.
- `wake_unsent`: the wake of the command is not acknowledged. This is the answer in the issuing run, whatever result was
  reported. A queued message gives `message_queued` instead. Forward the `delivery.fallback` of the command and run its
  `ackCommand`. Every later run gets the identical command again, which prints the same fallback and creates no second
  command.
- `dispatcher_stalled`: nobody is busy, although the command is open or its milestone is not acknowledged. `subject` is
  the task and `message` names the Dispatcher and what is missing. The Dispatcher must finish or reject the command, or
  deliver the milestone. The confirmation stays valid.

A settlement that answers `correct_receipt` keeps the command open ([build outputs](build-outputs.md), section 5). The
Dispatcher sends the correction to the Worker, so the answers above apply again, and `message` names the number of the
correction. After the last one the answer is `halt` with `cleanup_failed`, because the user has to decide. The receipts of
refused runs still count for the removed worktrees and branches in the summary.

A command that is still open in a closed group can never finish. It gives `cleanup_failed`.

A message that is queued in the Coordinator gives `wait` with `message_queued` before every step of phases A to C. The
user may use it to cancel. Only `unarchive-worker` and `unarchive-dispatcher` do not wait, because they restore a
message. They and a `disable-session` after a failed deletion also survive an interrupted run: they are returned once
more when their result was not seen.

**Race during an archive.** If a message arrived between the read and the call, the next answer is `unarchive-worker` or
`unarchive-dispatcher`, and after it `halt` with `new_run`. A message that an earlier archive cancelled gives
`lost_message`.

**End.** After `archive-self` the ledger is complete as soon as evidence shows the archived thread: `done`. If the
thread is still active in a later run, the checks of phase D run again. A message of the user after the `continue` code,
other than that code, gives `summary_unconfirmed`. If the issuing run ended before it showed the summary, the next call
returns the summary again with a new code.

**`deliver-summary`.** `mustInclude` holds the `code` and, each once, every removed worktree, deleted branch, disabled
session, deleted schedule, closed group and retained Worker, the link of every archived thread or its ID, what the
cleanups retained and the subject of everything in `stays`.

**`settle-task`.** The command is `task.settle` with `authSource: "user-confirmed"`,
`evidenceRef: "coordinator-cleanup:<confirmationId>"`, the task and the bound Worker. The payload is
`{"worktreePath": "…", "archiveBy": "lead", "inputDigest": "<64 hex>"}`. `commandId` is derived from the confirmation,
the group and the task. If the command output has `delivery.fallback`, forward each `hostCall` and run its `ackCommand`.

**`send-cleanup`.** `args` has `threadId`, `mode: "queue"`, a stored `clientRequestId` and `message`:

```text
/t3-task-cleanup
[t3-coordinator-cleanup:<plan12>:<subject12>]
Task: <taskId>
Worktree: <path>
Expected HEAD: <sha>
Input digest: <64 hex>
```

followed by the receipt instructions. The Worker ends that run with one JSON object, alone or in one fenced `json` block:

```json
{"marker": "[t3-coordinator-cleanup:<plan12>:<subject12>]", "worktreePath": "…", "headSha": "…",
 "inputsUnchanged": true, "gitStatusClean": true, "removedWorktrees": [], "deletedBranches": [], "retained": [],
 "diskFreeSummary": "…", "summary": "…"}
```

All fields are required. The only other field is the optional `buildOutputs`, the list of
[build outputs](build-outputs.md), section 4. It is not checked here. The receipt alone proves nothing: every removed worktree must be
gone from the disk and from Git's list, and the worktree must be cleaned. That means the expected HEAD, no changes and,
with a workflow state, the stage `cleaned-up`, no open resource and nothing of the ownership manifest left that a
cleanup removes, including Git's entry of a child worktree whose folder is gone. Otherwise the answer is
`cleanup_failed`. If the Worker changed in another way than by its cleanup, for example by a new child worktree, the
answer is `confirmation_void` and no proof of the cleanup is kept. A resource that the cleanup keeps must be recorded
with a kept disposition, not only be named under `retained`. A kept proof counts only while the same check holds and the
resources and children are exactly those of the proof, or when the worktree is gone. A worktree that cannot be read
gives `evidence_invalid`. A child worktree that appears after a grouped cleanup is listed in `stays`.

**`wait` reasons.** `cleanup_running`, `dispatcher_working`, `dispatcher_stalled`, `issuing_run_active`,
`message_queued`, `refresh_pending`, `summary_reply` and `wake_unsent`.

**`halt` reasons.** Evidence codes; `no_confirmation`, `ledger_damaged`; and with `final: true`: `confirmation_void`,
`action_refused`, `cleanup_failed`, `cleanup_receipt_missing`, `cleanup_ambiguous`, `inputs_changed`, `result_unknown`,
`archive_unproven`, `new_run`, `lost_message`, `schedule_not_deleted`, `session_not_disabled`, `late_receipt` and
`slot_reused`. `summary_unconfirmed` is not final: the next call returns the summary again.

`next` never returns an action while the issuing run of an unanswered step is active, except in the run that issued it,
where an unchanged target gives `action_refused`.

## 6. Proof that a human wrote a message

Checked against T3 Code 0.1.17. A message counts as written by a human only when every line holds:

1. `type` is `user_message`, `visibility` is `local` and `sourceThreadId` is this thread. In the compact form of 0.1.18
   both can be absent with this meaning. An item that still shows any field at its default value has the complete form,
   and then an absent one fails.
2. `createdBy` is `user` and `creationSource` is `web` or `mobile`. Agents, the CLI, automations and providers get other
   values.
3. `senderThreadId` is absent and `messageId` does not start with `scheduled-task-message:`. A scheduled prompt keeps the
   origin of whoever created the schedule, while an agent may have edited its text.
4. `updatedAt` equals the `requestedAt` of its run in `recentRuns`. T3 sets both from one clock value when a message starts
   its run at once. A queued message gets a later `updatedAt` when its run starts or when it is edited, and an agent can
   edit a queued message without changing its origin.

The whole message, without surrounding white space and backticks, must be the code. Otherwise a reply that quotes or
rejects the code could count as consent. The user must have seen what the code stands for: one run of the Coordinator
showed all texts of `mustInclude` in its messages before the message with the code and after the message that an earlier
confirmation used. Only the last message of the user (`createdBy: "user"`, scheduled prompts excepted) decides: another
text withdraws the code, and a last message that fails a rule or is cut never falls back to an earlier one. The final
summary and its `continue` code follow the same rules, from the run that issued the summary onward.

The codes of `confirm` are `confirmation_missing` (no message is the code, or it was withdrawn),
`confirmation_not_human` (rule 1 to 3), `plan_not_shown` (show the Dry-Run in full and ask again; a thread link that
changed since then also gives this code) and `confirmation_queued` (rule 4: ask the user to send it again while this
thread is idle). When no run showed all texts, the last run that showed some of them decides: `evidence_missing` if it
is cut or not completely in the read, otherwise `plan_not_shown`. An answer to an interactive question does not count.

A process under the same OS account can forge local files. That is the documented trust boundary.

## 7. Shared interfaces

- `communication/drift.py`: `compute_group_drift(repo, group, *, kenotex_ctx=None, skip_worktree=frozenset())` and
  `compute_task_drift(..., skip_worktree=frozenset())`. The set holds task IDs of this group whose worktree must not be
  read.
- `sidebar/records.py`: `open_work(repository, group, *, skip_worktree=frozenset())`.
- `communication/groups.py`: `record_digest(repo, group)` and `close_group(..., expect_record=None)`. A difference raises
  before any write, and the CLI exits with an error that contains `record changed`.
- `sidebar/archive.py`: `state_failures(thread, key, run_id, worktree)` is the check without task records.
- `sidebar/layout.py`: `organize_self(action)`.
- `scripts/t3-sidebar.py archive-worker`: reason `archive_deferred` while the task has an open `task.settle` whose frozen
  payload has `archiveBy: "lead"`. The plan of `tidy` skips such a Worker with the same reason.

## 8. Cleanup targets

With `--targets FILE` the retirement can also delete the worktree, the local branch and the remote branch of each Worker. FILE is the choice document
for `coordinatorCleanup` from [cleanup targets](cleanup-targets.md), section 2. Use the same file for `scope`, `collect`, `preflight` and `confirm`. `next` reads the
choice from the ledger. The reasons, the checks and the answers of the executor are described only there.

A saved preference only skips the question about the targets. The complete Dry-Run and the code of the user stay mandatory.

- **Refused choice.** `scope` answers `refused`, `collect` returns its empty answer, `preflight` has the verdict `refused`, and `confirm` stores nothing. `reasons` holds the code.
- **Evidence.** `scope` and `collect` also list the reads for the targets. `preflight` has the additional key `evidenceNeeded`. While it is not empty, the
  verdict is `blocked` with `evidence_missing` (and `confirm` likewise refuses with `evidence_missing` on an unexhausted unreadable target read in its fresh confirmation folder): repeat `collect` on the **same** phase folder until no missing target request remains (three calls per unreadable request give up so `preflight` finishes with `evidence_unreadable` rows and `confirm` reproduces the matching retained plan); start a new folder only when moving to a new phase or when the collection has expired. During execution (`reclaim-targets`), use a new folder on `evidence_needed` (after two collections without a usable result the affected targets are kept).
- **Dry-Run.** Each Worker has exactly three rows. `dryRun.targets` holds those with `delete` and `conditional`. A kept one is in `dryRun.stays` with the kind `cleanup_target`.
  These rows replace the two `stays` rows for the Worker's worktree and branch. The `text` of each row and each path of an inventory are in `mustInclude`.
- **Step.** `reclaim-targets` handles all selected targets of one Worker, directly after its archive. A Worker that is archived already gets it at the same place. Nothing is
  planned for a Worker without a `delete` or `conditional` row.
- **Action.** Fill a new folder with `t3-cleanup-targets.py observe --retirement T --action ID`, replace `{evidence}` in `argv` with it, and run the command. `ID` is the `id` of the
  action. On `evidence_needed` use another new folder and run the same command again. Call `next --result ok` only after `finished`.
- **Unfinished operation.** While its process is alive, `next` answers `wait` with `cleanup_running`. Otherwise the step stays outstanding under the rules of section 5, and a
  repeated action continues the same operation.
- **Kept during the run.** A failed observation, a Git lock or an ignored file keeps the target, and the retirement goes on. If a confirmed fact has changed, for example a new
  commit on the branch, `next` answers `halt` with `confirmation_void` and names the Worker and the reason in `changes`. The next preflight then shows the target as kept.
- **Partial removal.** If Git could not delete a worktree completely, its row is `removal_incomplete` and the retirement goes on. The rest of the folder is a result
  of this plan only in this run. A new preflight reports it as a blocker.
- **Other Coordinators.** A worktree in which the Coordinator of another active group works is kept with `protected_checkout`, in the Dry-Run and before each
  target. Their threads are part of the reads for the targets. When the host gives no usable answer about one, the targets are kept with `evidence_unreadable`, and
  the retirement goes on. `next` does not read them. The row of the executor decides.
- **Summary.** `summary.targets` has one row per Worker and target, with result and reason. Each `text` is in `mustInclude`.
- **A worktree that is already gone.** It gets the row `keep`, `already_absent`. Its branches can still be deleted when an earlier operation proves what was removed.
  Otherwise they are kept with `ownership_unproven`.
