# Red to Green record

Contract `0fa8a021`, with the form correction `89b2762`. Red patch `fbff1db2`, applied as `57c32f1`, then one fixture fix `beca34e` (the fake host called a method of the test class). Red run on `beca34e` through the test gate, one process per module: 39 of 39 new IDs failed by assertion, no errors, both preserved tests passed.

Most IDs stop at the first action of the stub. Their later assertions are proven only by the Green run, so the critical guards also get a mutation check there.

| ID | First failing assertion on the contract | Green |
| --- | --- | --- |
| `test_patrol_idle.Dimensions.test_damaged_records_are_never_idle` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.Dimensions.test_each_local_dimension_blocks` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.Dimensions.test_resolved_session_entry_no_longer_blocks` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.PullRequests.test_damaged_observations_prove_nothing` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.PullRequests.test_each_recorded_url_blocks` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.PullRequests.test_head_branch_and_draft_block` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.PullRequests.test_link_of_a_previous_lead_blocks` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.Reads.test_reads_stay_bounded` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.RoundTrip.test_five_zeros_pause_and_settle` | 'not_implemented' != 'observe' | pending |
| `test_patrol_idle.RoundTrip.test_work_keeps_the_schedule_running` | 'not_implemented' != 'observe' | pending |
| `test_patrol_lifecycle.Closing.test_disable_from_each_state` | 0 != 2 : ('{"action": "not_implemented"}', '') | pending |
| `test_patrol_lifecycle.Closing.test_group_close_and_an_operation` | 'not_implemented' != 'observe' | pending |
| `test_patrol_lifecycle.Closing.test_retirement_of_paused_and_unbound_schedules` | 'not_implemented' != 'observe' | pending |
| `test_patrol_lifecycle.Documents.test_documents_name_the_steps_and_the_limit` | Regex didn't match: '(?s)record-patrol.*patrol-check' not found in '[A | pending |
| `test_patrol_lifecycle.Prompt.test_stored_prompt_is_replaced_in_place` | 'patrol-check' not found in '[Autonomous Mode Hourly Patrol · Project  | pending |
| `test_patrol_lifecycle.Records.test_old_records_read_as_active` | None != 'active' | pending |
| `test_patrol_lifecycle.Records.test_schema_and_separate_heartbeats` | 'not_implemented' != 'observe' | pending |
| `test_patrol_lifecycle.Records.test_views_show_state_heartbeats_and_resolution` | None is not true : resolution must be persisted before rendering | pending |
| `test_patrol_recovery.Answers.test_failed_pause_ends_with_running_patrols` | 'not_implemented' != 'observe' | pending |
| `test_patrol_recovery.Answers.test_only_a_reported_state_settles` | 'not_implemented' != 'observe' | pending |
| `test_patrol_recovery.Messages.test_second_message_after_acknowledgement_and_rotation` | 'not_implemented' != 'observe' | pending |
| `test_patrol_recovery.Rebind.test_interrupted_enable_adopts_its_schedule` | 'not_implemented' != 'rebind' | pending |
| `test_patrol_recovery.Rebind.test_schedule_deleted_while_idle_paused` | 'not_implemented' != 'observe' | pending |
| `test_patrol_recovery.Rebind.test_unsuitable_schedules_are_refused` | 'not_implemented' != 'rebind' | pending |
| `test_patrol_recovery.Rollback.test_rollback_leaves_an_enabled_previous_schedule` | 'not_implemented' != 'observe' | pending |
| `test_patrol_recovery.Takeover.test_busy_takeover_stopped_after_the_deletion` | 'autonomousPatrol' not found in {'action': 'taken_over', 'activeDispat | pending |
| `test_patrol_recovery.Takeover.test_late_creation_of_a_former_lead` | 'not_implemented' != 'rebind' | pending |
| `test_patrol_recovery.Takeover.test_return_to_the_first_window` | 'not_implemented' != 'rebind' | pending |
| `test_patrol_resume.Hints.test_dispatcher_commands_carry_the_message` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Hints.test_hint_is_cheap_and_never_fails` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Hints.test_shell_outputs_and_released_lock` | None != 'active' | pending |
| `test_patrol_resume.Hints.test_status_step_finds_a_reopened_pull_request` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Hints.test_submit_forms_and_identities` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Races.test_late_enable_and_old_answers` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Races.test_publication_around_the_final_scan` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Races.test_receipt_during_a_second_check_keeps_the_operation` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Races.test_work_around_the_intent` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Wakes.test_second_work_event_restores_the_schedule` | 'not_implemented' != 'observe' | pending |
| `test_patrol_resume.Wakes.test_worker_result_without_deliver_wakes_the_dispatcher` | 'not_implemented' != 'observe' | pending |
