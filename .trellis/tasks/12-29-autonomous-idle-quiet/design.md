# Autonomous idle pause and activity resume

A grouped Autonomous session keeps its authorization and history while its hourly schedule is paused on the host. The Coordinator (lead) pauses the schedule after it proved all five work dimensions empty. From that moment every group command that sees open work returns a repeatable instruction that leads to an enabled schedule.

One asymmetry carries the design. A schedule that runs too much costs one empty patrol, and that patrol corrects the state. A schedule that stays paused while work exists is a lost wake-up. So only the lead changes the schedule, a pause needs fresh proof, and everything uncertain ends with an enabled schedule. Whoever else meets a paused schedule and open work sends the lead a message.

## Host facts

Measured on the live host on 2026-12-29 with a disposable schedule that was deleted afterwards:

- An update by `scheduledTaskId` answers with the complete schedule: `scheduledTaskId`, `enabled`, `boundThreadId`, `title`, `nextRunAt` (`null` while paused).
- `list_scheduled_tasks` includes paused schedules, for the project and by exact ID, with `enabled`, `boundThreadId` and `title`. The exact-ID list also returns `prompt`.
- After a deletion the exact-ID list is empty. An update or a second deletion answers `task_not_found`. A late update does not recreate the schedule.
- The ID of a new schedule contains an identity of the issuing call besides the `clientRequestId`. The design therefore never relies on `clientRequestId` to deduplicate a creation in a later turn.
- `pull_request_list` lists the pull requests of the thread's repository, with `url`, `headBranch`, `state`, `truncated` and `nextCursor`. It cannot filter by branch.

`schedule_task` is a synchronous call. It has no revision, so the host cannot order two updates. When the lead runs a later command, its earlier calls have returned or their turn has ended. That is the settlement rule for a pause. No other host evidence is needed.

## Modules and state

New files, each below 500 lines:

- `plugins/t3-workflow/autonomous/idle.py`: local snapshot, counts, digest
- `plugins/t3-workflow/autonomous/pr_evidence.py`: required pull request reads and their validation
- `plugins/t3-workflow/autonomous/patrol.py`: transitions, host calls, hint
- `plugins/t3-workflow/scripts/t3-autonomous-patrol.py`: argument parsing

They reuse the paths, locks, private reads and atomic replacement of `communication/group_store.py`. `t3-autonomous-state.sh` keeps enable, binding, decisions, disable and reports.

Optional additions to the version-1 session record, all declared in the closed schema:

| Field | Meaning |
|---|---|
| `patrolState` | `active` or `idle_paused`. Absent means `active` |
| `patrolOperation` | `{id, kind: "pause" \| "rebind", issuedAt, transfers}`. Present from the pause intent until the schedule is verified enabled. A `pause` is settled while `patrolState` is `idle_paused`, and unsettled otherwise. `rebind` means that the session has no schedule on the host. It always goes with `patrolState: active`, so it is always unsettled |
| `schedule.transfers` | The number of entries in the group's `previousLeads` when the check last found the schedule bound to the current lead. Absent means 0. `transfers` of an operation is the same number at the time it was written. The list only grows, so a number names one ownership period, also when a window becomes lead again |
| `idleHeartbeats[]` | `{operationId, at, scheduledTaskId, counts}` with the five zero counts. A separate list, so `patrols[]`, `PATROL_COUNT` and each reader of the last patrol keep their meaning |
| `pendingDecisions[].resolvedAt`, `.resolutionEvidence` | Set with `status: "resolved"` |

## Invariants

- **I-1** Only an enabled, identity-matched session of an active group with a bound schedule that belongs to the current lead can pause, and only on complete evidence of five zeros. The same evidence, or the unchanged snapshot of the pause just issued, is needed to call a pause settled.
- **I-2** The intent is durable before the final scan, and the scan is complete before the pause call is returned. Work is admitted first and looks for an intent afterwards. An operation is removed only when the host reported a schedule of the session enabled. While one exists, each later Dispatcher turn that sees work can send the lead one more message.
- **I-3** One lead command, `patrol-check`, decides every transition from the operation and a schedule state that the host reported for that operation. It settles the ownership of the schedule before it looks at the work. The answer to a host call only settles. It never leads to another pause.
- **I-4** Locks are taken as `autonomous_session -> group -> task`, and none is held across a host call. Hints are attached after the locks are released. They read only and never fail or change the command.
- **I-5** Disable is the single closing write. After it no patrol command writes, and no schedule of the session may remain. A new lead looks up, creates or deletes schedules only after the turns of the former leads ended.
- **I-6** The host reads of one check are bounded by unsettled tasks, takeovers and open pull requests. A finished `local-v2` task costs none. A finished cross-repo task costs one or two, because it has no flow record, and only in a check without local work.

## Idle evidence

`idle.py` reads the group record and every task directly, not through board pages.

| Dimension | Source |
|---|---|
| `openTasks` | `overlay_v2_task` and `task_is_open` over a checked flow read of each `local-v2` task. Queued work and a pending convergence count as open |
| `openDecisions` | Group decisions with `status == "open"` and session `pendingDecisions[]` that are not `resolved` |
| `openCommands` | `OPEN_COMMAND_STATUSES` |
| `pendingDeliveries` | `is_pending_outbox`, plus the actionable receipts of `reconcile.list_candidates`. Its body becomes a function over a given group record, because the check already holds the group lock |
| `openPullRequests` | The host observation below |

Each flow is read once per scan and shared by all rows. For the local dimensions a worktree is probed only when a publication receipt has to be classified.

A read or shape error makes the dimension `null`, with a reason code and the record ID. The result is then "not idle" and the patrol continues. The snapshot digest covers `record_content_digest`, the receipts and the session identity, bound schedule and unresolved entries. Without local work it also covers the recorded pull request URLs and head branches from the reader below, with the read errors of the worktrees. So everything that selects a pull request is part of it. The operation is not part of it, because the intent changes it.

### Pull requests

The complete list of open pull requests of the repository is the authority. A recorded pull request that is missing from it is not open, so merged and closed ones need no read of their own.

The check returns the reads to make. The first one is always needed, reads 2 to 4 only without local work:

1. `list_scheduled_tasks` with the bound ID. After a takeover that is not finished (see below) also `t3_thread_read` of each former lead.
2. `pull_request_list` with `state: "open"` and `limit: 100`, through its last page.
3. `list_thread_pull_requests` for the current lead, the active Dispatcher, each task whose cleanup is not settled, and each settled task that recorded neither a branch nor a URL. The `previousLeads` of this group are read too, because a pull request can be linked only there. Retired Dispatchers are not read: they open no pull request, and the ones they merge are recorded in `pr.merge`.
4. `pull_request_read` for each recorded or linked URL of another repository, unless a completed `pr.merge` command has `reconciledMergedAt` for it.

Recorded URLs come from every group-owned record that carries one, whatever its delivery state: `notifications[].prUrl`, `completedPublication`, `reportedPublication`, `settledPublications[]`, `pub-*`, `cont-*` and `result-*` receipts, frozen `pr.merge` payloads, and `published_pr_url` of each task worktree that still exists, with or without a receipt. One reader collects them, and only in a check without local work. More sources cost nothing for this repository, because they only select rows of the open list. An open pull request is linked when its URL is recorded or listed for a thread, or its head branch belongs to a task of the group. Drafts count as open.

The caller saves the verbatim answers, each page with the cursor it was requested with, and echoes the `request` object (`purpose`, `issuedAt`, `snapshot`, `operationId`). The validator requires each named read, an unbroken cursor chain and a last page without `truncated` or `nextCursor`. `thread_not_found` is a final answer for a deleted thread. Any other error, an observation older than ten minutes or from the future, or a changed digest makes the dimension unknown, with its reason.

## The check

`t3-autonomous-state.sh` forwards `patrol-check` and `resolve-pending` to the Python script before its shared flag loop. Both print one JSON object, take `--group`, `--target-ref`, `--session` and `--lead`, and refuse a caller that is not the current lead. A session that is disabled, replaced or mismatched is refused without a write.

`patrol-check` without a file answers `observe` with the reads. `patrol-check --file` takes the answers. Each answer carries the `request` that the next file echoes. After a returned host call the same command takes the answer of that call as the schedule state, so there is no separate confirmation. `request.purpose` is `check` for a run that began without a file, and `settle` from the first returned host call on. Only `check` can lead to a pause. The first matching row wins. "Work" means local work, a linked open pull request in the file, or unreadable local evidence.

| Schedule in the file | Operation, work | Answer and write |
|---|---|---|
| any | The `request` names another operation or is too old | `observe` again with the same purpose, no write |
| Host error | any | `observe` again with the same purpose, no write |
| any | Takeover not finished, a former lead has an active turn or its read is missing. Skipped for a `rebind` with the current number of transfers, which was only answered after this row | `wait`, no write |
| Another ID | `rebind` | `active` if the schedule is enabled, is bound to the lead and has the session ID in its title. Its ID and `schedule.transfers` are stored and the operation is removed. Otherwise refused |
| None is bound, or absent (`task_not_found` or an empty exact-ID list) | any | `rebind`. A new `rebind` operation, or the existing one with the current number of transfers, and `patrolState: active` |
| Bound to another thread | any | `takeover` with the deletion, no write |
| Paused | none | `paused_elsewhere`, no write. A person paused it by hand |
| Paused | present, no work, and valid pull request evidence of zero or the unchanged snapshot of this pause | `idle_paused`. `patrolState: idle_paused`, the operation stays |
| Paused | present, no work, no pull request answers in the file | `observe` with purpose `settle`, no write |
| Paused | present, work or invalid pull request answers | `resume` with `schedule_task(scheduledTaskId, enabled: true)`. The operation stays |
| Enabled | purpose `settle` | `active`. The operation is removed, `patrolState: active` |
| Enabled | work | `busy` with the counts and record IDs. Same write |
| Enabled | no local work, pull request evidence missing or invalid | `observe` with the reasons. Same write |
| Enabled | proven idle | `pause` with `schedule_task(scheduledTaskId, enabled: false)` |

"The unchanged snapshot of this pause" means that the request belongs to the current operation, came with its pause call, is at most ten minutes old and has the digest of the present local records. A publication that was settled or written to a worktree's `crState` during the call changes the digest, so its pull request is looked up. Without a bound ID and without former leads, the first call already answers `rebind`. Each row that finds the schedule bound to the lead also stores `schedule.transfers`.

A failed pause ends as `active` with patrols running, and the next patrol tries again. A late answer to an old resume names an old operation and changes nothing. A schedule that is already paused is never prepared again, so a changed scan cannot discard its operation. After a host error the lead repeats the read or the call once. If that fails too, it ends the turn, and the operation keeps the need visible.

For `pause` the command holds the session lock and then the exclusive group lock. It first writes the intent (a new operation and `patrolState: active`) and only then takes the final local snapshot and compares the digest. If anything differs, it removes the intent and answers `busy`. The host has just reported the schedule enabled, so nothing is lost. Otherwise it adds one heartbeat and returns the pause call. Grouped flow writers hold the group lock in shared mode and are excluded. A Worker writes its receipt without the group lock, and then reads the session. Because each side writes before it reads, the scan sees the receipt or the Worker sees the intent and wakes the Dispatcher.

### Interruptions

| The lead stops after | What remains |
|---|---|
| Intent, before the pause call | The schedule runs. The next patrol settles it |
| Pause call, before its check | Without work the schedule is silently paused, as intended. New work meets the operation, and a queued message brings the lead back to the check |
| Message of the Dispatcher, before the enable call | The operation remains. The next Dispatcher turn or lead command that sees work asks again |
| Enable call, before its check | The schedule runs. The next patrol settles it |

The Dispatcher never changes the schedule, because a pause call of the lead may still be on its way. Its message is queued behind the lead's current turn, so the check always runs after that call ended.

**Limit.** The wake-up guarantee covers work that a group record or a receipt shows. A pull request exists on the host before any local record of it, and the URL in `crState` is written before the receipt. For a task that runs under a command this does not matter, because the task stays open until its receipt. It matters only when a person continues a finished task by hand, that turn stops between opening the pull request and writing the receipt, and the lead's turn also stops between the pause call and its check. The pull request is then found like one that was reopened on the host: by the next group command, message or status request that leads to a check. No local hook can close this gap completely, because the host acts first.

### Missing and foreign schedules

**Lookup.** The lead lists the schedules of the project. Those with the session ID in the title belong to the session, as the template writes it. Those bound to another thread are deleted. One that is bound to the lead's own thread is adopted by an update with `enabled: true`, or one is created from the template when there is none. Further ones are deleted.

**Rebind.** The lead makes the lookup and passes the answer of the adoption or creation to the check, which binds it. The check already verifies the current lead and the operation. `bind-schedule` stays as it is, so it still refuses to overwrite an ID, also for a former lead. The enable step of a grouped session without a schedule uses the same path. An interrupted enable therefore adopts its first schedule.

**Takeover.** It is unfinished while `previousLeads` has more entries than `schedule.transfers` says. A window that becomes lead again starts a new takeover, even if the stored schedule is its own. The old schedule is bound to the former window, and enabling it would inject patrols there. A former lead that is still in a turn may also hold a creation that it has not made yet. So the check first requires that no former lead, other than the current lead itself, has an active run. A deleted thread counts as ended. On `wait` the lead tells the user and repeats the check later. Afterwards a former lead cannot create one, because each patrol command refuses it. The new lead then deletes the old schedule and passes the empty exact-ID list to the check, which answers `rebind`. The state is derived from stored fields, so the hint below points to the check until it is finished, with or without work and also after a lost answer.

### Disable and retirement

The order stays: delete on the host, then one `disable`. The lead also deletes each schedule that the lookup above finds, which covers a replacement that was created but not bound. After an unfinished takeover it waits for the former leads first, as above. A failed deletion there is reported like one of the bound schedule. `disable` removes the operation and keeps `patrolState` and the heartbeats for the report. If the check or `bind-schedule` refuses a new schedule, the caller deletes the schedule it just created. The self-heal step of the patrol prompt uses the same lookup.

`group close`, also with `--force`, is refused while the enabled session of the group has an operation, and names the disable procedure. A closed group ends its patrols through the self-heal step, which a paused schedule never runs. The check reads the session without a lock under the group lock. A pause takes that lock exclusively and refuses a closed group, so none can start later. Closing a group with a running schedule stays as it is.

Retirement disables the session before it closes the group, and deletes a paused schedule by its ID because it is listed. An unbound schedule of the retiring thread is already the blocker `schedule_unknown`. Its evidence keeps the title in addition, and a schedule of another thread with the ID of an enabled session in the title becomes the existing blocker `schedule_foreign`, which names the check. An unfinished takeover of an enabled session is the same blocker, because a creation could still follow. Creation, disable and retirement all run in the lead's own turns, one after the other.

`resolve-pending --id PD --evidence TEXT` closes a Checklist B entry whose blocker has demonstrably ended. The same input again changes nothing, and other evidence for a resolved entry is refused.

## Resume instruction

`patrol.attach` runs once at the end of `group_cli.dispatch_group`. There the group ID is known for every form, including commands read from standard input, and all locks are released. It answers only commands whose role is known, and each role gets its own form. Reads without an identity (board, task state, the reconcile listing) and all other commands keep their output. It reads the session without a lock and stops when there is no enabled session, or neither an operation nor an unfinished takeover. For an operation it also needs work. An open command, open decision or pending outbox entry in the group record is enough. Only without one does it read flows, receipts and session entries. It then adds the key `autonomousPatrol`:

| Command | Role | Value |
|---|---|---|
| `submit` in both forms with `--lead`, `bootstrap` | lead, verified by the command | `{"action": "resume", "operationId", "hostCall", "checkCommand"}` when the pause is settled and no takeover is unfinished. The lead executes the enable call and passes its answer to the check. Otherwise `{"action": "settle", "operationId", "checkCommand"}`, and the lead runs the check |
| `submit` without `--lead` | unknown | `{"action": "settle", "operationId", "checkCommand"}` without a lead ID in the command. The check needs the caller's own thread ID and refuses everyone except the lead, so no unverified caller gets a schedule call. The answer is the same when no Dispatcher is bound |
| `claim`, `notify`, `reconcile` with a receipt, `complete` | Dispatcher, already verified by the command against the active Dispatcher and epoch | `{"action": "notify", "operationId", "notification"}`. The Dispatcher sends it with `group notify --deliver`, at most once per turn, and makes no schedule call |

`operationId` is `null` for a takeover. The Dispatcher skill runs `claim` in every wake before it consumes a receipt, so the work that woke it is still visible there. The native bridge does not submit. It composes an instruction for the lead, which submits as usual.

`notification` is a complete `milestone` with fixed text. Its ID is made of the operation (or `takeover` and the lead), the epoch and the number of such notifications in the group record that are no longer pending. While one is pending the ID stays the same and `group notify` returns the same outbox entry. After it was acknowledged and the need remains, the next one gets a new ID. A new epoch gives new IDs. The answer to such a notification itself gets no key. This needs no new stored field.

Commands of a Worker get no key. An error in this part gives `{"action": "unavailable", "reason": …}` and leaves the answer and exit code as they were.

A Worker result, publication or continuation changes no group command. When it is actionable and an operation or an unfinished takeover exists, `_emit_worker_delivery_meta` sends the existing Dispatcher wake even without `--deliver`. `--no-send` and the delivery switch keep their meaning and return the wake as the caller's host call. The woken Dispatcher gets the key at its `claim`.

| Output | Addition |
|---|---|
| `status`, `enable` | `PATROL_STATE=active\|idle_paused` for an enabled session. `PATROL_OPERATION=pause\|rebind` only while it is unsettled |
| `show` | `PATROL_STATE` for an enabled session |
| `queue-pending` | `PATROL_HINT_JSON=<one line>` only when an operation exists. The slot lock (fd 9) is closed before the helper starts |
| `record-patrol`, grouped | `PATROL_CHECK_COMMAND=<command>`, a pointer for a session with the previous prompt text |
| `t3-flow.py group …` | `autonomousPatrol` as above |
| Worker commands | No new key. The delivery object in `T3_FLOW_DELIVERY_JSON` keeps its shape |

## Audit views and instructions

The live panel, the offline page and the grouped Markdown report show the patrol state and the idle heartbeats as their own localized block: time, schedule, five zero counts. The text says "found idle" and does not claim that the host paused. `session_row` gets `patrolState`, also for standalone and closed sessions (`active` without the field), so the bridge republishes the same row. A resolved Checklist B entry is shown as resolved with its evidence instead of the waiting text. Standalone Markdown stays byte-identical. Legacy files are never rewritten by a read.

**Stored prompts.** The host stores the prompt of an existing schedule. With the previous text a session keeps its hourly patrols and does not pause. The lead sends the current template with `schedule_task(scheduledTaskId, prompt)` when `enable` answers `ALREADY_ACTIVE=1` and when the user asks for the status. An update changes only the given fields, so a repeat is harmless and a paused schedule stays paused.

**Status on request.** When the user asks for the status and the session is `idle_paused` or has an operation, the lead also runs the check. This is how a pull request that was reopened only on the host is found. The shell commands `status`, `show` and `report` stay free of side effects.

The grouped prompt template runs `patrol-check` after `record-patrol`, and the coordinator skill runs it after the last verified settlement. Updated texts: the autonomous-mode skill and protocol, the coordinator skill, one rule in the dispatcher skill (send the notification), `standing-rules.md`, `native-ui-bridge.md`, and the installer inventory. Native tools and the ACP fallback execute the same calls.

## Acceptance

| Criteria | Evidence |
|---|---|
| AC-1 | Real CLI round trip with a stateful fake scheduler: five zeros, one heartbeat, exact pause call, `ACTIVE=1`, `PATROL_STATE=idle_paused`, unchanged history |
| AC-2 | One case per dimension and per damaged input: task on a later board page, queued task, convergence, session entry, actionable receipt, corrupt flow, truncated or broken cursor chain, old and future observation, each URL source alone. A group with 40 settled tasks, removed worktrees and a deleted Worker thread becomes idle with a bounded list of reads. An open pull request linked only to a previous lead blocks, as does one recorded only in an acknowledged notification or only in the `crState` of a worktree. Finished cross-repo tasks cost exactly the stated reads |
| AC-3 | Both submit forms, also from standard input and as a replay, with `--lead` (enable call) and without it (only the check, which refuses a caller that is not the lead), a second command kind, `claim`, `notify` and the reconcile write return the key of their role. Board, the reconcile listing and a retired Dispatcher get none. The documented wake order (board, claim, reconcile) sends the message before the receipt is consumed. The documented status step finds a reopened pull request. It repeats until the check saw the schedule enabled. A Worker receipt without `--deliver` wakes the Dispatcher |
| AC-4 | Barrier tests admit work before the intent, between intent and host call, and before the last check. A real Worker result is published around the final scan, the Dispatcher ends its turn, and the lead stops after the pause call: the pause was refused, or the queued message restores the schedule without another command. A second check of an already paused schedule keeps the operation when a receipt arrives meanwhile. A late enable after a newer pause converges. An answer to an old operation writes nothing. A publication that is settled during the pause call, or only written to `crState`, is not reported as `idle_paused`, and one written before the final scan stops the pause |
| AC-5 | Host error, `task_not_found`, lost creation answer, interrupted enable, and repeated steps: the lead reaches `active` and one owned schedule, identical bytes on repetition. A failed pause ends the check without a second pause call. A second message goes out after the first was acknowledged and the lead stopped, also after a Dispatcher rotation. A schedule deleted while `idle_paused` gives `settle` and `PATROL_OPERATION=rebind` |
| AC-6 | Disable from `active`, `idle_paused`, unsettled pause and `rebind`: cleanup receipt, archive, both reports, refusal of later steps. `group close` with an operation is refused and works after disable. Retirement of a paused session deletes its schedule, and blocks on an unbound one in its own or a former window and on an unfinished takeover |
| AC-7 | Old live and archived fixtures through `status`, `show`, report, panel, bridge and offline page: `active`, byte-identical files, standalone golden unchanged |
| AC-8 | Absent, disabled and standalone sessions get no new key and no new file. Two streams stay separate. A takeover, idle or busy, with work arriving after the deletion with an unbound schedule of the former lead, with a lost bootstrap answer, with a stop after the deletion followed only by `group submit`, with a former lead that is held before its creation, and with a return to the first window while the second is held, ends with one enabled schedule in the new window |
| AC-9 | New tests are classified in the isolation guard. A stored previous prompt is upgraded in place. The rollback steps leave an idle paused session with the previous prompt and an enabled schedule. The CE-5 suites pass on the final SHA |

Order of work: evidence and validator, transitions with the fake scheduler, admission hook, disable and rebind, views, then prompt and skills. The prompt changes last, because nothing pauses before it.

## Rollback

While the new code is still installed, for each enabled grouped session: finish a `rebind` or a takeover. Then send one update of the bound schedule with the previous prompt template and `enabled: true`. The old prompt asks for no pause, and its commands all exist in the old code. Pass the answer to the check, which only settles, and verify `PATROL_STATE=active`. Turning the mode off does the same for a session that is no longer needed. Then revert the code. The old code ignores the added fields, and the additive schema fields stay declared.
