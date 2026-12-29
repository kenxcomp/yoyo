# TDD contract: autonomous idle pause and activity resume

`design.md` gives the invariants (I-1 to I-6), the check table, the interruption rules and the complete case lists (acceptance table). `implement.md` gives the mandatory guards. This file fixes the forms that both roles rely on: commands, JSON shapes, output keys, reason codes, texts and test IDs. Where it differs from the design in form, this file wins. Where it differs in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

`BASELINE` is `c491bba5108754f5232807fbd80db6ddc2933e07`.

## 1. Commands

```text
bash scripts/t3-autonomous-state.sh patrol-check    --group G --target-ref REF --session SID --lead THREAD [--file PATH|-]
bash scripts/t3-autonomous-state.sh resolve-pending --group G --target-ref REF --session SID --lead THREAD --id PD-001 --evidence TEXT
```

- Both print one JSON object on one line and exit with 0 for every answer of the check table.
- A refusal has exit code 2, a reason in stderr that starts with `t3-autonomous-patrol: `, an empty stdout and no write. Refused are: a missing option, a caller that is not the current lead, an unknown or closed group, a session that is absent, disabled, replaced or of another group or target, a malformed `--file`, a `rebind` with a schedule that is paused, foreign or without the session ID in its title, and an answer for another schedule ID while no `rebind` exists and an ID is bound.
- The commands run from any worktree of the repository. They never change the group record or a flow record.
- The session ID stays the token that `enable` printed. `--file -` reads standard input.

### Answer of `patrol-check`

| Key | Content |
| --- | --- |
| `action` | `observe`, `wait`, `rebind`, `takeover`, `paused_elsewhere`, `idle_paused`, `resume`, `active`, `busy` or `pause` |
| `sessionId`, `groupId` | The session and its group |
| `operationId` | The operation after this answer, or `null` |
| `patrolState` | `active` or `idle_paused` after this answer |
| `request` | `{"purpose": "check" or "settle", "issuedAt", "snapshot", "operationId"}`. The next file echoes it. `issuedAt` has the form `2026-12-29T09:00:00Z`, `snapshot` is a hex digest |
| `reads` | List of `{"tool", "args"}`: the host reads whose answers the next file must contain. Present for `observe`, `wait`, `takeover` and `rebind`, may be empty |
| `hostCall` | `{"tool", "args"}`. Only for `pause`, `resume` and `takeover` |
| `title` | Only for `rebind`: the title that a new schedule must have. It contains the session ID |
| `counts` | The five dimensions as numbers, or `null` for an unknown one. Present for `observe`, `busy`, `pause`, `idle_paused` and `resume` |
| `items` | `{dimension: [record IDs or URLs]}` for each dimension that is not zero. Goes with `counts` |
| `reasons` | List of `{"code", "dimension", "id"}`. `dimension` and `id` may be `null`. Empty when nothing is wrong |
| `checkCommand` | The shell command of the next check with all identity options, without `--file` |

The dimensions are `openTasks`, `openDecisions`, `openCommands`, `pendingDeliveries` and `openPullRequests`. A dimension is `null` when its evidence is missing or damaged. `openPullRequests` is also `null` while no read was requested because of local work.

Host calls:

- pause: `{"tool": "schedule_task", "args": {"scheduledTaskId": ID, "enabled": false}}`
- resume: `{"tool": "schedule_task", "args": {"scheduledTaskId": ID, "enabled": true}}`
- takeover: `{"tool": "delete_scheduled_task", "args": {"scheduledTaskId": ID}}`

### File of `patrol-check --file`

```json
{"request": {"purpose": "check", "issuedAt": "...", "snapshot": "...", "operationId": null},
 "answers": [{"tool": "list_scheduled_tasks", "args": {"scheduledTaskId": "..."}, "result": {"tasks": []}}]}
```

- `request` is the object of the last answer, unchanged. `answers` holds each host answer verbatim in `result`, with the tool and the arguments of its call. For `schedule_task` only `scheduledTaskId` has to be in `args`, and not even that for a creation. Other keys of `args` are ignored there.
- The schedule state is the last answer of `schedule_task` or of `list_scheduled_tasks` with a `scheduledTaskId`. An empty list proves the absence of exactly the ID in its `args`. A list without an ID proves nothing and is ignored. The answer of `delete_scheduled_task` is ignored too.
- A host error is an object with `"_tag": "OrchestratorMcpFailure"` and a `code`.
- A file without a schedule state, while an ID is bound, answers `observe` like a host error, with the code `schedule_missing`.
- Read forms: `t3_thread_read {"threadId"}`, `pull_request_list {"state": "open", "limit": 100}` and for each further page the same with `cursor`, `list_thread_pull_requests {"threadId"}` and for each further page the same with `cursor`, `pull_request_read {"repository": "owner/name", "number": N}`. `reads` names only the first page. The caller adds the further ones until `nextCursor` is `null`.
- The list of a thread may hold pull requests of other repositories. An open one of them needs its own `pull_request_read`. The check then answers `observe` again with that read added and the code `read_missing`.
- A former lead has an active turn when `activeRunId` is not `null`, `pendingRequestCount` is not 0, or `status` is not one of the idle statuses that the retirement already uses.

Reason codes of the check: `schedule_missing`, `host_error`, `operation_changed`, `observation_expired`, `observation_future`, `snapshot_changed`, `read_missing`, `read_failed`, `read_invalid`, `pages_incomplete`, `lead_active`, `flow_unreadable`, `receipt_unreadable`, `record_unreadable`, `worktree_unreadable`. Tests compare the action, the dimension and the ID. They compare the code only for `schedule_missing`, `operation_changed`, `observation_expired`, `observation_future` and `snapshot_changed`.

### Answer of `resolve-pending`

`{"resolved": true, "changed": true or false, "pending": <the entry>}`. The entry has `status: "resolved"`, `resolvedAt` and `resolutionEvidence`. An unknown ID or other evidence for a resolved entry is refused.

## 2. Outputs of existing commands

`autonomousPatrol` in the answer of `t3-flow.py group ...`, by role as in the table of the design:

```text
{"action": "resume", "operationId", "hostCall", "request", "checkCommand"}
{"action": "settle", "operationId", "checkCommand"}
{"action": "notify", "operationId", "notification"}
{"action": "unavailable", "reason"}
```

- `request` of `resume` has the purpose `settle` and `snapshot: null`, so the hint needs no flow read. The lead executes `hostCall` and passes its answer with this `request` to `checkCommand --file`.
- `checkCommand` holds `--lead` only where the command verified the lead. Elsewhere the caller adds its own thread ID, and the check refuses it when that is not the lead.
- `notification` passes `group validate group-notification`, has `kind: "milestone"`, `terminal: true` (the existing rule for each milestone), the current `epoch`, and an ID that starts with `patrol-`.
- `PATROL_HINT_JSON` of `queue-pending` holds `{"action": "settle", "operationId", "checkCommand"}`. `PATROL_CHECK_COMMAND` of a grouped `record-patrol` holds the same command. Both come without `--lead`.
- `PATROL_STATE` and `PATROL_OPERATION` are lines of `status` and `enable`. `show` has the JSON key `PATROL_STATE`. `enable` prints them in both branches. An enabled standalone session prints `PATROL_STATE=active` and nothing else that is new.
- The refusal of `group close` names `disable`.
- Retirement: `schedule_foreign` has the schedule ID as subject for a schedule with the session ID in its title, and the session ID as subject for an unfinished takeover. A listed schedule without a title counts as one that names no session.

Views. The session row has `patrolState`. The state of the live panel has `idleHeartbeats`, a list of the stored records, only when the session has at least one. All three views are Chinese:

- state labels `巡检中` (`active`) and `空闲暂停` (`idle_paused`)
- each heartbeat has the text `发现空闲`, its time, its schedule ID, and the five counts with the labels `未完成任务`, `待决策`, `未完成命令`, `待处理投递`, `未合并 PR`
- a resolved Checklist B entry has `已处理` and `处理依据` with its evidence, and not the text `已安全暂停等待用户介入`

## 3. Points that tests rely on

- `HOME` and `T3_AUTONOMOUS_STATE_DIR` are temporary. A test may read the session file, and write an older or damaged one before a command.
- The session file is replaced with exactly one `os.replace` per write, whose destination ends with the name of the session file. For `pause` the first one stores the intent, the final scan follows, and the second one stores the heartbeat or removes the intent. A test may stop a child before or after any of them by patching `os.replace` in a wrapper that starts `scripts/t3-autonomous-patrol.py patrol-check ...` with `runpy`.
- `scripts/t3-autonomous-patrol.py` takes the same arguments as the forwarded command, beginning with its name.
- The age of an observation is `request.issuedAt` against `time.time()`. A test may edit `issuedAt` in the file. The limit is ten minutes.
- Locks are `fcntl.flock` on the existing lock files. A test may hold them and expects no deadlock within 20 seconds.
- `T3_FLOW_AUTO_DELIVER=0` disables delivery and gives `fallback_host_call` with the host call. A fake transport is an executable in `T3_ACP_MCP_CALL`.
- The fake host is stateful, orders the calls of all windows and answers with the fields of the design section "Host facts" and the shapes in `tests/fixtures/`. A test plays the lead only through printed commands and host calls.
- Every new test class of Red inherits, directly or not, from `ObservationFixture`, `SidebarFixture` or `GroupFixture`, so the isolation guard classifies it without a new entry. No module of Red keeps a copy of `os.environ` at import time.
- `bootstrap` and `bind` of `SidebarFixture` leave a group without open work. An unacknowledged `dispatcher.init` is open work.
- The grouped patrol prompt is the first `text` block below the heading of section 3B in `references/autonomous-mode-protocol.md`.
- The stubs of `patrol-check` and `resolve-pending` print `{"action": "not_implemented"}` with exit 0. Blue replaces them.
- The file lists of both roles are in `tdd-paths.json`. Every other file is frozen. `autonomous/hints.py` (`attach` and the Worker wake) and `autonomous/session.py` (session record access) are optional splits of `patrol.py`, so that each file stays below 500 lines. A test never needs a flag or a variable that production code reads only for tests.

## 4. Documents

The document test looks for these names and headings and for nothing else in the wording:

- `references/autonomous-mode-protocol.md`: `patrol-check`, `resolve-pending`, `autonomousPatrol`, `PATROL_STATE`, and headings that contain `Accepted limit`, `Stored prompts` and `Rollback`. The section of the limit names `pull request`, `receipt` and `by hand`. The first `text` block of 3B runs `patrol-check` after `record-patrol`.
- `skills/t3-autonomous-mode/SKILL.md` and `skills/t3-branch-coordinator/SKILL.md`: `patrol-check` and `autonomousPatrol`. `skills/t3-branch-dispatcher/SKILL.md`: `autonomousPatrol` and `group notify`.
- `references/standing-rules.md` and `references/native-ui-bridge.md`: `patrolState`.
- `README.md`: `idle`. `README_CN.md`: `空闲`.

## 5. Test IDs

New behavior, Red on the contract commit. IDs are `<module>.<class>.<method>`. One method covers its row of the design and of the guards with subtests.

`test_patrol_idle.RoundTrip`
- `test_five_zeros_pause_and_settle` (AC-1)
- `test_work_keeps_the_schedule_running` (AC-1, AC-2; `busy` with counts and IDs)

`test_patrol_idle.Dimensions`
- `test_each_local_dimension_blocks` (AC-2)
- `test_damaged_records_are_never_idle` (AC-2)
- `test_resolved_session_entry_no_longer_blocks` (AC-2, `resolve-pending`)

`test_patrol_idle.PullRequests`
- `test_each_recorded_url_blocks` (guard D9, ledger check D9)
- `test_link_of_a_previous_lead_blocks` (guard D15)
- `test_head_branch_and_draft_block` (AC-2)
- `test_damaged_observations_prove_nothing` (AC-2)

`test_patrol_idle.Reads`
- `test_reads_stay_bounded` (D3, I-6)

`test_patrol_resume.Hints`
- `test_submit_forms_and_identities` (guard D25, D21)
- `test_dispatcher_commands_carry_the_message` (AC-3; wake order, `complete`, retired Dispatcher, reads without a key)
- `test_status_step_finds_a_reopened_pull_request` (D22)
- `test_hint_is_cheap_and_never_fails` (guard D17)
- `test_shell_outputs_and_released_lock` (D10, ledger check D24 part 3)

`test_patrol_resume.Wakes`
- `test_worker_result_without_deliver_wakes_the_dispatcher` (guard D8)
- `test_second_work_event_restores_the_schedule` (guard D2)

`test_patrol_resume.Races`
- `test_work_around_the_intent` (AC-4, ledger check D24 part 1)
- `test_receipt_during_a_second_check_keeps_the_operation` (guard D18)
- `test_late_enable_and_old_answers` (guard D6)
- `test_publication_around_the_final_scan` (guard D19)

`test_patrol_recovery.Answers`
- `test_only_a_reported_state_settles` (guard D1)
- `test_failed_pause_ends_with_running_patrols` (D20)

`test_patrol_recovery.Rebind`
- `test_interrupted_enable_adopts_its_schedule` (guard D5)
- `test_schedule_deleted_while_idle_paused` (D23)
- `test_unsuitable_schedules_are_refused` (AC-5)

`test_patrol_recovery.Takeover`
- `test_busy_takeover_stopped_after_the_deletion` (guard D7)
- `test_return_to_the_first_window` (guard D4)
- `test_late_creation_of_a_former_lead` (AC-8)

`test_patrol_recovery.Messages`
- `test_second_message_after_acknowledgement_and_rotation` (guard D14)

`test_patrol_recovery.Rollback`
- `test_rollback_leaves_an_enabled_previous_schedule` (D20, AC-9)

`test_patrol_lifecycle.Closing`
- `test_disable_from_each_state` (AC-6)
- `test_group_close_and_an_operation` (guard D13, ledger check D24 part 2)
- `test_retirement_of_paused_and_unbound_schedules` (AC-6)

`test_patrol_lifecycle.Records`
- `test_schema_and_separate_heartbeats` (D11)
- `test_views_show_state_heartbeats_and_resolution` (D12, AC-7)
- `test_old_records_read_as_active` (AC-7; new outputs, unchanged files)

`test_patrol_lifecycle.Prompt`
- `test_stored_prompt_is_replaced_in_place` (D16, AC-9)

`test_patrol_lifecycle.Documents`
- `test_documents_name_the_steps_and_the_limit` (D26, CE-4)

Preserved behavior. These may pass before and after, and are never counted as Red:

- `test_patrol_lifecycle.Preserved.test_sessions_without_an_operation_get_no_key` (AC-8)
- `test_patrol_lifecycle.Preserved.test_bind_schedule_still_refuses_another_id`
- All existing suites. No assertion of a frozen file changes.

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_patrol_*.py'
```
