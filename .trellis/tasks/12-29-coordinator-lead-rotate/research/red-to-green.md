# Red to Green

## Red

- Contract: `2292568b9035ea31d15cb4e2f021eb17de8ddaee`
- Red delegate commit: `a5bed4b75abbda48054e50949400293b6b725edd`, applied as `7724d9d68a043612cf6e940cbdfa4e512a7785b3`
- Commands: the five of `tdd-contract.md` section 5, each through the test gate

All 61 new IDs failed through an assertion, none through an error or a skip. The three preserved IDs passed. 48 of them stop at the same first step, because `prepare` is a stub. So their guards are also checked with mutations after Green. The table shows the first failed assertion of each ID.

| Test ID | Failing assertion on the Red commit |
| --- | --- |
| `test_lead_turns.Count.test_new_and_legacy_groups_read_zero_and_stay_identical` | `AssertionError: 'leadTurnsSinceRotate' not found in {'activeDispatcherThreadId': 'dispatcher', 'completedOpsSinceRefresh': 0, 'consensus': [], 'dispat` |
| `test_lead_turns.Count.test_twenty_runs_make_the_refresh_due` | `AssertionError: 'recorded' not found in {'action': 'not_implemented'} : lead-turn must report whether it recorded evidence: {'action': 'not_implemente` |
| `test_lead_turns.Count.test_threshold_is_configured_and_validated` | `AssertionError: 'leadTurnsSinceRotate' not found in {'activeDispatcherThreadId': 'dispatcher', 'completedOpsSinceRefresh': 0, 'consensus': [], 'dispat` |
| `test_lead_turns.Count.test_only_rotation_takeover_and_reset_restart` | `AssertionError: 'recorded' not found in {'action': 'not_implemented'} : lead-turn must report whether it recorded evidence: {'action': 'not_implemente` |
| `test_lead_turns.Count.test_queued_request_counts_once_when_it_runs` | `AssertionError: 'recorded' not found in {'action': 'not_implemented'} : lead-turn must report whether it recorded evidence: {'action': 'not_implemente` |
| `test_lead_turns.Count.test_skipped_reports_after_accept_are_counted_later` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_turns.Count.test_unusable_evidence_is_never_recorded` | `AssertionError: 'recorded' not found in {'action': 'not_implemented'} : lead-turn must report whether it recorded evidence: {'action': 'not_implemente` |
| `test_lead_turns.Sidecar.test_sidecar_never_reaches_a_group_scan` | `AssertionError: 'recorded' not found in {'action': 'not_implemented'} : lead-turn must report whether it recorded evidence: {'action': 'not_implemente` |
| `test_lead_turns.Sidecar.test_reminder_comes_once_per_threshold` | `AssertionError: 'recorded' not found in {'action': 'not_implemented'} : lead-turn must report whether it recorded evidence: {'action': 'not_implemente` |
| `test_lead_turns.Sidecar.test_documents_name_the_commands` | `AssertionError: False is not true : skills/t3-branch-coordinator/SKILL.md must name group lead-turn` |
| `test_lead_rotate.Prepare.test_prepare_keeps_the_lead_and_repeats` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Prepare.test_summary_and_pull_request_bounds` | `AssertionError: 0 == 0 : rotation must refuse (summary_invalid): {"action":"not_implemented"}` |
| `test_lead_rotate.Prepare.test_workspace_and_launch_arguments` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Prepare.test_expired_cancelled_and_stale_records_are_replaced` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Prepare.test_confirmation_is_used_once` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Prepare.test_queued_and_hub_confirmations_are_accepted` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Prepare.test_prepare_refusals_write_nothing` | `AssertionError: 0 == 0 : rotation must refuse (confirmation_invalid): {"action":"not_implemented"}` |
| `test_lead_rotate.Accept.test_only_the_transfer_fields_change` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Accept.test_rebound_notifications_are_sent_by_id` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Accept.test_crash_after_the_commit_leaves_pending_deliveries` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Accept.test_winner_may_repeat` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Refusals.test_each_refusal_leaves_the_files_identical` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Refusals.test_lost_launch_answer_still_accepts` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Refusals.test_threads_with_another_role_are_refused` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate.Refusals.test_second_thread_and_subagent_are_refused` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.Transfer.test_two_accepts_have_one_winner` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.Transfer.test_accept_against_cancel` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.LateWrites.test_takeover_and_close_with_a_stuck_rotation` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.LateWrites.test_late_submit_of_the_former_lead` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.LateWrites.test_session_writers_need_the_live_lead` | `AssertionError: 0 != 2 : ('enable', 'ALREADY_ACTIVE=1\nACTIVE=1\nSESSION_ID=auto-20261229T163313Z-ee6d0638\nPROJECT_KEY=private-var-folders-26-zmp9cp5` |
| `test_lead_rotate_races.LateWrites.test_enable_of_the_former_lead_around_accept` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.LateWrites.test_every_session_writer_and_caller_is_known` | `AssertionError: 0 != 2 : ('enable', 'ALREADY_ACTIVE=0\nACTIVE=1\nSESSION_ID=auto-20261229T163241Z-1e441eb0\nPROJECT_KEY=private-var-folders-26-zmp9cp5` |
| `test_lead_rotate_races.LateWrites.test_callers_pass_the_live_lead` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.LateWrites.test_late_bookkeeping_keeps_the_rebound_entries` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_races.LateWrites.test_inquiry_across_a_rotation_gets_one_outcome` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_idle_session_ends_with_a_disabled_schedule` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_active_session_ends_with_an_enabled_schedule` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_interruption_around_each_host_call` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_work_during_the_move_resumes` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_missing_schedule_after_waive_prepare_and_cancel` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_second_rotation_in_between` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_patrol.Rotation.test_finished_migration_repairs_as_enabled` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_link_and_watch_then_unwatch_in_a_later_turn` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_four_quiet_pull_requests_move` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_no_watch_without_a_proven_continuation` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_continuation_numbers_go_on_up_to_the_limit` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_pages_and_rows_that_need_nothing` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_unreadable_or_missing_watches_change_nothing` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Watches.test_lost_answers_and_ended_turns` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Hub.test_without_a_hub_no_state_is_read` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Hub.test_answer_in_flight_is_applied_once` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Hub.test_stored_but_unsent_answer_is_asked_again` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_only_an_idle_former_lead_is_archived` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_message_during_the_archive_is_found_later` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_takeover_during_the_archive` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_attempt_and_question_survive_a_new_handoff` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_second_attempt_waits_for_the_first` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_archive_of_the_user_is_left_alone` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_interrupted_review_submits_no_command_twice` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_instruction_queued_in_the_preparing_run_is_listed` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
| `test_lead_rotate_followup.Archive.test_accept_during_the_former_turn_finishes_alone` | `AssertionError: 'not_implemented' not found in ('prepared',) : CLI must answer with one of ('prepared',): {'action': 'not_implemented'}` |
