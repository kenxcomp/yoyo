# TDD contract: coordinator turn reminder and confirmed lead rotation

`design.md` gives the invariants (I-1 to I-8), the rules and the complete case list of each ID (last table). `implement.md` gives the mandatory guards. This file fixes the forms that both roles rely on: commands, JSON shapes, output keys, codes, texts and test IDs. Where it differs from the design in form, this file wins. Where it differs in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

`BASELINE` is `21fec6c6311f2fb44d93910486ef1b785b58cafb`.

## 1. Commands

```text
python3 -B scripts/t3-flow.py group bootstrap ... [--lead-refresh-threshold N]
python3 -B scripts/t3-flow.py group lead-turn --group G --lead T --file F|- [--reset]
python3 -B scripts/t3-flow.py group lead-rotate prepare --group G --lead T --confirmed-by REF --summary-file F --file OBS
python3 -B scripts/t3-flow.py group lead-rotate accept  --group G --lead T --handoff ID --file OBS [--no-send]
python3 -B scripts/t3-flow.py group lead-rotate cancel  --group G --lead T
python3 -B scripts/t3-flow.py group lead-rotate status  --group G --lead T [--file OBS]
python3 -B scripts/t3-flow.py group lead-rotate record  --group G --lead T (--reviewed-through N | --continuation | --archive-before OBS)
python3 -B scripts/t3-flow.py group lead-rotate finish  --group G --lead T [--file OBS] [--waive REASON]
bash scripts/t3-autonomous-state.sh enable|bind-schedule|record-decision|queue-pending|record-patrol|disable ... [--lead T]
```

- `T` is always the caller's own thread ID. `--file -` reads standard input.
- An answer is one JSON object on standard output with exit code 0.
- A refusal of `lead-rotate` has a nonzero exit code, an empty stdout, no write, and a stderr that starts with `t3-flow: lead-rotate refused: CODE: `. Section 6 lists the codes. A caller that is not the live lead, or lost against another command, also finds `state=STATE lead=THREAD` and the link of the live lead in that line.
- A refusal of a session write has exit code 2, a stderr that names `--lead`, and no write.
- Every command except `lead-turn` runs from any worktree of the repository and needs an existing group.

### `group lead-turn`

The file holds the raw answer of `t3 thread show ID --messages 0 --json` or of `t3_thread_read`. Both have the object `thread` with `threadId` and `activeRunId`. The answer has the keys `groupId`, `recorded`, `reason`, `leadTurnsSinceRotate`, `leadRefreshThreshold`, `leadRefreshDue` and `remind`.

- `recorded: false` comes with exit code 0, `remind: false` and one of the reasons `evidence_unusable` (no JSON, no active run, another thread, no ordinal), `not_lead`, `unknown_group`, `group_closed`, `lock_busy`, `sidecar_damaged`, `write_failed`.
- A repeated or older ordinal of the live lead is `recorded: true` and changes no count.
- `--reset` replaces a sidecar in any state, also a damaged one. A normal report never replaces a damaged one.
- When a report passes several thresholds at once, `remind` is true once.

### Observation file

`status`, `finish` and `record --archive-before` take the form of `patrol-check --file`:

```json
{"request": {"purpose": "check", "issuedAt": "2026-12-29T09:00:00Z", "snapshot": null, "operationId": "lh-..."},
 "answers": [{"tool": "t3_thread_read", "args": {"threadId": "..."}, "result": {}}]}
```

`request` is the object of the last `status` answer, unchanged. It is older than ten minutes or of another handoff: `status` answers as without a file, with the code `observation_expired` or `handoff_replaced` in `reasons`. `finish` and `record` refuse it with that code.

`prepare` and `accept` take the same file without `request`. `answers` holds each host answer verbatim in `result` with its tool and arguments. A host error is an object with `"_tag": "OrchestratorMcpFailure"` and a `code`. A page chain is one answer for each page, in reading order.

| Command | Answers that must be there |
| --- | --- |
| `prepare` | `t3_thread_read {"threadId": T}` newest page first, and further pages with `beforePosition`, until the first item of the active run is included. `list_thread_pull_requests {"threadId": T}` with all pages (`cursor`) |
| `accept` | `t3_thread_list`, whose `currentThreadId` is `T`. `t3_thread_read {"threadId": T, "afterPosition": -1}`, one page. Other arguments of both are free, but none has `environmentId` |
| `status`, `finish`, `record --archive-before` | The reads that the last `status` answer named in `reads`, with all further pages |

Forms of the pages: a thread read has `thread`, `items`, `recentRuns`, `hasMore` and `earlierPosition` as in `tests/retirement_support.py` (`pages`). A page of `afterPosition` has no `earlierPosition`. A list page has `threads` and `nextCursor`. A page of pull requests has `pullRequests` and `nextCursor`.

### `prepare`

Answer: `{"action": "prepared" or "unchanged", "groupId", "handoffId", "state": "pending", "expiresAt", "watchedPullRequests": [urls], "hostCall"}`.

- `handoffId` matches `lh-[0-9a-f]{32}`.
- `hostCall` is `{"tool": "t3_thread_launch", "args": {"title", "message", "clientRequestId", "workspaceStrategy"}}` and has no other argument. `workspaceStrategy` is `{"type": "root"}` when the lead's `worktreePath` is null, the main checkout or no worktree of this repository, otherwise `{"type": "existing_worktree", "worktreePath": PATH}`.
- The first line of `message` is `T3_LEAD_HANDOFF_V1 <handoffId>`. Each line of the summary follows as a quoted line with the prefix `> `. The message contains `group lead-rotate accept`, the group ID and the thread ID of the former lead. It contains no path of the installed scripts, so an update between the two commands changes nothing.
- A repeat with the same `--confirmed-by` while the handoff is pending and unexpired returns the stored handoff with `unchanged` and writes nothing, whatever summary it passes. Another reference is refused with `handoff_pending`.
- `--confirmed-by` is 1 to 512 characters of one line. The command stores it and does not look it up.
- Watched rows are those with `state` `open` and `watching: true`.

### `accept`

Answer: `{"action": "accepted" or "unchanged", "groupId", "handoffId", "leadThreadId", "previousLeadThreadId", "epoch", "delivery": {"rebound", "lead"}, "status"}`. `rebound` and `lead` are the answers of the existing delivery (`delivered`, `fallback`, their counts) or null when nothing was sent. `status` is the answer of `status` without a file. The lead bind token goes to stderr as in `bootstrap`. The new `leadLink` is `link` of the caller's own thread read.

### `cancel`

Answer: `{"action": "cancelled" or "unchanged", "groupId", "handoffId", "state": "cancelled"}`. An expired pending handoff can be cancelled too.

### `status`

| Key | Content |
| --- | --- |
| `action` | `observe` (no usable file), `remaining` (something is open), `done` (run `finish`) or `none` (nothing to follow up) |
| `groupId`, `handoffId`, `state` | `handoffId` and `state` are null without a handoff |
| `fromLeadThreadId`, `toLeadThreadId`, `leadThreadId` | The last one is the live lead |
| `request`, `reads` | For the next file. `reads` is the complete list with only the first page of each. The caller adds the further ones |
| `remaining` | Ordered list of open entries. Empty for `observe`, `done` and `none` |
| `pendingDeliveries` | Outbox IDs of pending entries for or from the live lead |
| `notes` | List of `{"code", "id"}` that need no action: `archived_without_check`, `former_lead` |
| `reasons` | List of `{"code", "id"}` why a file was not used |
| `checkCommand` | The shell command of the next `status`, without `--file` |

An entry is `{"step", "code", "subjects", "hostCalls", "command", "ask", "endTurn"}`. `subjects` are thread IDs or URLs. `hostCalls` is a list, maybe empty. `command` is a shell command or null. `ask` is a text for the user or null. Only entries whose turn has come have one of the three. With `endTurn: true` the calls are the last ones of this turn, so the caller first does everything else.

`reads` of an accepted handoff: `t3_thread_read {"threadId": OLD, "limit": 100}` with pages back to the review bound, `t3_thread_read {"threadId": T, "limit": 1}`, `t3_thread_list {"projectId": P}` until both threads were seen or no page is left, `list_thread_pull_requests` of both threads, and `list_scheduled_tasks {}`. An attempt for another thread adds the read of that thread and of its issuer. Tests execute what `reads` names and rely on no exact list.

| Step | Code | Next action |
| --- | --- | --- |
| `pin` | `not_pinned` | `command` starts `t3-sidebar.py pin` for the new thread |
| `wait` | `lead_active` | `hostCalls`: `t3_thread_wait` for each former thread with an active run, a pending request or a status that is not idle. A thread that is `waiting` only for its watched pull requests is idle |
| `messages` | `messages_open`, `evidence_missing` | `messages` (below), and `command`: `record --reviewed-through` with the position of the first listed message |
| `patrol` | `patrol_open` | `command`: the `patrol-check` of the enabled session with `--lead T` |
| `watches` | `watch_moved` | `hostCalls`: `unwatch_pull_request {"url", "threadId": OLD}` |
| `watches` | `watch_missing` | `hostCalls`: `link_pull_request` only without a row, then `watch_pull_request`, both `{"url", "threadId": T}`. `endTurn: true` |
| `watches` | `continuation_missing` | `command`: `record --continuation` |
| `watches` | `continuation_blocked`, `continuation_limit`, `watch_unreadable`, `watch_unavailable` | None. The lead tells the user |
| `archive` | `blocked` | None, because an earlier step is open |
| `archive` | `busy`, `role_conflict`, `attempt_outstanding`, `evidence_missing` | None |
| `archive` | `still_pinned` | `hostCalls`: `t3_thread_organize` with `unpin` |
| `archive` | `ready` | `command`: `record --archive-before` |
| `archive`, `earlier_archive`, `lead_archived` | `message_during_archive` | `hostCalls`: `t3_thread_organize` with `unarchive`, or `ask` |

- `messages` is a key of this entry, not of the answer: a list of `{"position", "messageId", "sender", "createdBy", "creationSource", "marker", "runId", "runStatus", "commandId", "text"}` for each `user_message` after the bound. `sender` is `senderThreadId` or null. `marker` is the first word of the text when it has the form `T3_NAME_V1`, otherwise null. `runStatus` is the state in `recentRuns` or null. `commandId` is `<handoffId>-m<position>`. `text` has at most 200 characters.
- `earlier_archive` is an attempt for a thread that is neither the former lead of this handoff nor the live lead. It is also shown while a later handoff is pending, cancelled or absent. `lead_archived` is the case "A takeover during the archive". Only there `status` answers a caller that is no longer the lead.
- Former threads are the rows of `previousLeads` from the period of the handoff on, without the live lead. `wait` and `watches` look at each. `messages` and `archive` look only at `fromLeadThreadId`. The others get a `former_lead` note.
- When a watch tool does not exist, the caller adds an answer for `watch_pull_request` or `unwatch_pull_request` with a host error to the file. This `status` then returns `watch_unavailable` and no watch call.
- The successful answer to the archive call is an answer with the tool `t3_thread_organize`, the arguments `{"action": "archive", "threadId": OLD}` and a result that is no host error.

### `record`

- `--reviewed-through N`: `{"action": "recorded" or "unchanged", "reviewedThrough"}`. A lower or equal number changes nothing.
- `--continuation`: `{"action": "recorded", "number": n, "hostCall"}`. `hostCall` is `schedule_task` with `title` `Lead rotation follow-up (<handoffId>, n)`, `prompt`, `schedule: {"type": "once", "runAt"}`, `bindToCurrentThread: true` and `clientRequestId` `<handoffId>-c<n>`. The number is stored first. A number above the limit is refused with `continuation_limit`.
- `--archive-before OBS`: `{"action": "recorded", "hostCall"}` with `t3_thread_organize {"action": "archive", "threadId": OLD}`. Refused with `steps_open`, or with `attempt_outstanding` while an earlier attempt is not settled.

A listed schedule proves a continuation when its title contains the handoff ID, `boundThreadId` is `T`, `enabled` is true, `blockedByPolicy` is not true and `nextRunAt` is in the future. One with `nextRunAt` in the past or null has run and is ignored. Any other one is `continuation_blocked`.

### `finish`

Answer: `{"action": "finished" or "unchanged", "groupId", "handoffId", "state": "finished", "hostCalls"}`. `hostCalls` has `delete_scheduled_task {"scheduledTaskId"}` for each task in the file whose title contains the handoff ID. Without `--waive` the file is required and an open entry is refused with `steps_open`. With `--waive` the file is optional. Each `finish` removes a settled archive attempt. A waiver also removes an unsettled one when the caller issued it, or when the file shows that its issuing run has ended.

## 2. Outputs of existing commands

- Board, each group: `leadTurnsSinceRotate`, `leadRefreshThreshold`, `leadRefreshDue`. With a handoff also `leadRotation`: `{"handoffId", "state", "expiresAt", "fromLeadThreadId", "fromLeadLink", "toLeadThreadId", "toLeadLink"}`. The last two are null before `accept`. All present keys stay.
- Group record: `leadRefreshThreshold`, `leadRotation` and `leadContinuity` with the field names of the design. A group without a rotation and without the option gets none of them. `leadRotation` also holds `fromLeadLink` and `toLeadLink`.
- `rebind` of `patrol-check` has the new key `enabled`, always a boolean. The caller creates the schedule with it.
- `queuePending` of `crossrepo/guard.py` and the `disable` command of the retirement have `--lead` with the live lead when the session is selected by its group. A standalone selector gets no `--lead`.
- `--lead` of a session write needs a grouped session. For a standalone one it is refused.

## 3. Points that tests rely on

- `HOME`, `T3_AUTONOMOUS_STATE_DIR` and `T3_KERRIGAN_STATE_DIR` are temporary. A test may read the group record, the sidecar and the session file, and write an older or damaged one before a command. The bind key stays untouched. An edited immutable field of `leadRotation` gives `handoff_changed`.
- `prepare`, `accept`, `cancel`, each `record` and `finish` replace the group record exactly once with `os.replace`. A test may stop a child before or after it with `REPLACE_BARRIER` of `tests/patrol_support.py`.
- The new modules read the time only through `time.time()`. A test shifts it in a wrapper that patches `time.time` and starts the script with `runpy`. A handoff expires 1800 seconds after `issuedAt`.
- `accept` takes the session lock of the group, `repo_groups` and the group lock, also when no session exists. A test may hold them with `fcntl.flock` and expects no deadlock within 20 seconds. A damaged session file does not stop `accept` and stores no `pausedSessionId`.
- The sidecar is `<git-common-dir>/t3-project-groups-v1/lead-turns/<groupId>.json`.
- `T3_FLOW_AUTO_DELIVER=0` gives `fallback_host_call`. A fake transport is an executable in `T3_ACP_MCP_CALL`.
- The fake host is stateful, orders the calls of all windows, and models runs, queued messages, watches, one-time schedules and the end of a turn after a watch call. It returns only fields that the design lists or that `tests/fixtures/sidebar-host.json`, `retirement-host.json` and `cross-repo-host.json` show. A test plays the lead only through printed commands and host calls.
- `t3_thread_wait` ends when the run has ended, or answers with `next`.
- Every new test class of Red inherits, directly or not, from `ObservationFixture`, `SidebarFixture` or `GroupFixture`, so the isolation guard classifies it without a new entry. No module of Red keeps a copy of `os.environ` at import time.
- Session writers are the subcommands of `scripts/t3-autonomous-state.sh` whose `case` branch calls `with_session_lock`: the six of section 1. The Python code that names one of them for execution or for a caller is `inquiry/sessions.py`, `retirement/phases.py` and `crossrepo/guard.py`. A new writer or caller must fail the inventory test.
- Before Blue is merged, `lead-turn` and `lead-rotate` answer `{"action": "not_implemented"}`, and `--lead-refresh-threshold` and the new `--lead` are accepted and ignored.
- The file lists of both roles are in `tdd-paths.json`. Every other file is frozen.

## 4. Documents

The document test looks for these names and for nothing else in the wording:

- `skills/t3-branch-coordinator/SKILL.md`: `group lead-turn` in step 4 before the Kerrigan `route` or directly next to it, `leadRefreshDue`, `lead-rotate prepare`, `lead-rotate accept`, `lead-rotate cancel`, `lead-rotate status`, `lead-rotate finish`, `T3_LEAD_HANDOFF_V1`. The line with `accept` stands before the first `group bootstrap` command.
- `skills/t3-autonomous-mode/SKILL.md` and `references/autonomous-mode-protocol.md`: `--lead` in the grouped session writes. The first `text` block of section 3B in the protocol has `--lead` in each of them. The protocol names `enabled: false` for `rebind`.
- `references/communication.md`: `lead-rotate`, `lead-turn`, `leadContinuity`, with a pointer to `references/lead-rotation.md`, which holds the details. The first file is read by every coordinator and has a size budget (`benchmarks/test_replay.py`). `references/sidebar.md`: `lead-rotate`.
- `README.md` and `README_CN.md` of the plugin: `lead-rotate`.

## 5. Test IDs

New behavior, Red on the contract commit. IDs are `<module>.<class>.<method>`. One method covers its cases of the design with subtests.

`test_lead_turns.Count` (LR-01)
- `test_new_and_legacy_groups_read_zero_and_stay_identical`
- `test_twenty_runs_make_the_refresh_due`
- `test_threshold_is_configured_and_validated`
- `test_only_rotation_takeover_and_reset_restart`
- `test_queued_request_counts_once_when_it_runs` (guard D1)
- `test_skipped_reports_after_accept_are_counted_later` (guard D1)
- `test_unusable_evidence_is_never_recorded`

`test_lead_turns.Sidecar` (LR-02)
- `test_sidecar_never_reaches_a_group_scan` (check D15)
- `test_reminder_comes_once_per_threshold`
- `test_documents_name_the_commands`

`test_lead_rotate.Prepare` (LR-03)
- `test_prepare_keeps_the_lead_and_repeats`
- `test_summary_and_pull_request_bounds`
- `test_workspace_and_launch_arguments`
- `test_expired_cancelled_and_stale_records_are_replaced`
- `test_confirmation_is_used_once` (guard D10)
- `test_queued_and_hub_confirmations_are_accepted` (guard D11)
- `test_prepare_refusals_write_nothing`

`test_lead_rotate.Accept` (LR-04)
- `test_only_the_transfer_fields_change`
- `test_rebound_notifications_are_sent_by_id`
- `test_crash_after_the_commit_leaves_pending_deliveries`
- `test_winner_may_repeat`

`test_lead_rotate.Refusals` (LR-05)
- `test_each_refusal_leaves_the_files_identical`
- `test_lost_launch_answer_still_accepts` (guard D2)
- `test_threads_with_another_role_are_refused` (guard D5)
- `test_second_thread_and_subagent_are_refused`

`test_lead_rotate_races.Transfer` (LR-04)
- `test_two_accepts_have_one_winner`
- `test_accept_against_cancel`
- `test_role_that_appears_under_the_lock_is_refused` (guard D5)

`test_lead_rotate_races.LateWrites` (LR-06)
- `test_takeover_and_close_with_a_stuck_rotation` (guard D4)
- `test_late_submit_of_the_former_lead`
- `test_late_bind_of_the_former_lead` (review C2)
- `test_session_writers_need_the_live_lead` (guard D6)
- `test_enable_of_the_former_lead_around_accept`
- `test_every_session_writer_and_caller_is_known`
- `test_callers_pass_the_live_lead`
- `test_late_bookkeeping_keeps_the_rebound_entries` (guard D6)
- `test_inquiry_across_a_rotation_gets_one_outcome` (both checks D6)

`test_lead_rotate_patrol.Rotation` (LR-07)
- `test_idle_session_ends_with_a_disabled_schedule`
- `test_active_session_ends_with_an_enabled_schedule`
- `test_interruption_around_each_host_call`
- `test_work_during_the_move_resumes`
- `test_missing_schedule_after_waive_prepare_and_cancel` (guard D3)
- `test_second_rotation_in_between` (guard D3)
- `test_watched_pull_request_moves_after_the_patrol` (review C1)
- `test_finished_migration_repairs_as_enabled` (guard D3)

`test_lead_rotate_followup.Watches` (LR-08)
- `test_link_and_watch_then_unwatch_in_a_later_turn` (check D13)
- `test_four_quiet_pull_requests_move` (guard D13)
- `test_no_watch_without_a_proven_continuation` (guard D13)
- `test_continuation_numbers_go_on_up_to_the_limit` (guard D13)
- `test_pages_and_rows_that_need_nothing`
- `test_unreadable_or_missing_watches_change_nothing` (check D14)
- `test_lost_answers_and_ended_turns`

`test_lead_rotate_followup.Hub` (LR-09)
- `test_without_a_hub_no_state_is_read`
- `test_answer_in_flight_is_applied_once`
- `test_stored_but_unsent_answer_is_asked_again` (guard D8)

`test_lead_rotate_followup.Archive` (LR-10)
- `test_only_an_idle_former_lead_is_archived`
- `test_message_during_the_archive_is_found_later` (guard D7)
- `test_takeover_during_the_archive`
- `test_attempt_and_question_survive_a_new_handoff` (guard D9)
- `test_second_attempt_waits_for_the_first` (guard D9)
- `test_archive_of_the_user_is_left_alone` (guard D9)
- `test_interrupted_review_submits_no_command_twice`
- `test_instruction_queued_in_the_preparing_run_is_listed` (guard D17)
- `test_accept_during_the_former_turn_finishes_alone` (guard D12)

Preserved behavior. These may pass before and after, and are never counted as Red:

- `test_lead_rotate.Preserved.test_plain_takeover_and_close_are_unchanged`
- `test_lead_rotate_patrol.Preserved.test_plain_takeover_still_ends_enabled` (guard D3)
- `test_lead_rotate_races.Preserved.test_unrotated_and_standalone_calls_without_lead`
- All existing suites. No assertion of a frozen file changes.

Commands, from the repository root. The test gate allows one module for each call, and the modules may run at the same time:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_lead_turns.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_lead_rotate.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_lead_rotate_races.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_lead_rotate_patrol.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_lead_rotate_followup.py'
```

## 6. Refusal codes of `lead-rotate`

| Code | When |
| --- | --- |
| `unknown_group`, `group_closed` | No such group, or it is closed. `status` still answers for a closed group |
| `not_lead` | The caller is not the live lead |
| `retirement_active` | An active or damaged retirement ledger of the lead |
| `handoff_pending`, `handoff_unfinished` | `prepare` while another handoff is pending, or an accepted one of this period is not finished |
| `confirmation_used`, `confirmation_invalid` | The reference was used before, or has a wrong form |
| `summary_invalid`, `too_many_pull_requests` | The bounds of the design |
| `evidence_invalid`, `evidence_missing` | A malformed file or answer, or an answer or page that is not there. A first message with `textTruncated: true` is also `evidence_missing`, because a longer read repairs it |
| `no_handoff` | No handoff to accept, cancel, record or finish |
| `handoff_changed` | Unknown ID, a changed field, or a token that does not verify |
| `handoff_expired`, `handoff_cancelled`, `handoff_accepted`, `handoff_finished` | The state forbids the command |
| `handoff_stale` | The lead or the period of the group has moved on |
| `thread_foreign` | The caller was not launched by the former lead for this handoff, or its project, environment, workspace or first message differs |
| `thread_not_top_level`, `role_conflict` | A subagent, or a thread with another role or the hub |
| `observation_expired`, `handoff_replaced` | The request of the file is too old or of another handoff |
| `steps_open`, `continuation_limit`, `attempt_outstanding` | As described above |

Tests compare a code only when exactly one row fits the case. With an ID of an earlier handoff, `accept` answers `handoff_changed`.
