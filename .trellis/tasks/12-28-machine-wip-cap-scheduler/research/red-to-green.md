# Red to Green

Red: the final test files on the contract stubs (2ceceb3), in an isolated worktree. Green: the same files on 085e704. Every ID failed on an assertion, none with an error. `...` stands for `plugins/t3-workflow/tests`.

The first proof on 891d968 had the same 61 IDs. The replay was needed because the fixtures below changed.

| Test ID | First failed assertion on the stubs | Final |
| --- | --- | --- |
| `test_wip_admission.Admission.test_fifo_wakes_and_claims` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_admission.Admission.test_project_ceiling_and_execution_project` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_admission.Admission.test_race_for_the_last_slot` | AssertionError: 0 != 1 : one contender must queue in the last-slot race | OK |
| `test_wip_admission.Admission.test_three_slots_over_repositories_and_groups` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_admission.Admission.test_v1_task_behind_grouped_leases` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_admission.Preferences.test_invalid_cap_refuses_and_invalid_metrics_does_not` | AssertionError: 0 == 0 : invalid wip cap must refuse without payload | OK |
| `test_wip_admission.Preferences.test_raised_or_removed_ceiling_wakes_waiters` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_admission.Preferences.test_scopes_revisions_and_limits` | AssertionError: None != {'global': 3, 'project': None} : unset global ceiling must default to three | OK |
| `test_wip_admission.Routes.test_counted_routes_at_full_capacity` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_admission.Routes.test_exempt_planning_at_full_capacity` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_admission.Routes.test_single_track_approval_is_counted` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_flow.History.test_historical_marked_launches_can_continue` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_flow.History.test_historical_records_are_gated_at_their_next_transition` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_flow.Pausing.test_changed_host_and_rotation_keep_the_place` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_flow.Pausing.test_decision_completes_only_after_dispatch` | AssertionError: 0 == 0 : wip_dispatch_missing must refuse without payload | OK |
| `test_wip_flow.Pausing.test_pause_wakes_next_and_resume_waits` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_flow.Pausing.test_v1_waiter_resumes_after_wake_and_repair` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_a_terminal_event` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_single_track_stage_one` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_single_track_stage_three` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_single_track_stage_two` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_tdd_stage_three` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_tdd_stage_two` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_no_lease_survives_v1_terminal_events` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_flow.Terminal.test_reconcile_and_duplicates_release_once` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_flow.Terminal.test_retry_and_bind_reuse_the_lease` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_marked_modes.CrossRepository.test_launch_pause_resume_and_release` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_marked_modes.CrossRepository.test_resolution_waits_for_release_and_fifo` | AssertionError: None != 'wip_observation_required' : expected scheduler outcome wip_observation_required | OK |
| `test_wip_marked_modes.CrossRepository.test_send_crashed_before_intent_is_executable_after_rotation` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_marked_modes.CrossRepository.test_steer_and_observe_run_in_either_order` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_marked_modes.CrossRepository.test_steer_joins_only_a_live_run` | AssertionError: None != 'wip_observation_required' : expected scheduler outcome wip_observation_required | OK |
| `test_wip_marked_modes.Direct.test_direct_launch_pause_resume_and_release` | AssertionError: 'not_implemented' != 'ready' | OK |
| `test_wip_marked_modes.Direct.test_rejected_steer_keeps_live_launch_lease` | AssertionError: 'not_implemented' != 'ready' | OK |
| `test_wip_marked_modes.Direct.test_repeat_window_and_rotation` | AssertionError: 'not_implemented' != 'ready' | OK |
| `test_wip_marked_modes.Observing.test_closure_and_settlement` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_marked_modes.Observing.test_deleted_thread_releases_only_its_own_lease` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_marked_modes.Observing.test_forced_close_drops_tickets_and_offers` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_marked_modes.Observing.test_retirement_releases_a_proven_marked_worker` | AssertionError: 'not_implemented' != 'ready' | OK |
| `test_wip_marked_modes.Observing.test_unbound_recovery_schedule_allows_retirement_preflight` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_marked_modes.Observing.test_unproven_observations_release_nothing` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_recovery.Crashes.test_crash_after_bind_commit_and_lost_launch_reply` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_recovery.Crashes.test_crash_after_terminal_origin_commit` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_recovery.Crashes.test_crash_around_release_registry_publication` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_recovery.Crashes.test_crash_at_each_boundary` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_recovery.Crashes.test_drain_keeps_unconfirmed_reservation` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_recovery.Offers.test_attention_for_dead_dispatchers` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_recovery.Offers.test_lost_and_disabled_delivery_is_replayed` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_recovery.Offers.test_rotation_with_unmatched_send_intent` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_recovery.Offers.test_unclaimed_offer_expires_and_defers` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_recovery.Registration.test_arming_calls_ticks_and_retirement` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_recovery.Registration.test_registration_survives_crash_and_drain_race` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_recovery.Registration.test_stale_and_unavailable_registration` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_repair.Loss.test_lost_store_requires_override_and_recounts_before_payload` | AssertionError: 0 == 0 : wip_registry_damaged must refuse without payload | OK |
| `test_wip_repair.Loss.test_no_payload_while_damaged` | AssertionError: 'revision' not found in {'outcome': 'not_implemented'} : cap preferences must return a revisio | OK |
| `test_wip_repair.Mirror.test_interrupted_initialization_is_not_damage` | AssertionError: 0 != 86 : must interrupt before replacement of registry.mirror.json: exit 0:  | OK |
| `test_wip_repair.Mirror.test_mirror_restores_leases_and_order` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_repair.Mirror.test_repair_counts_inflight_reservation` | AssertionError: 'leases' not found in {'outcome': 'not_implemented'} : inspection must expose scheduler leases | OK |
| `test_wip_repair.Safety.test_unsafe_store_and_busy_lock` | AssertionError: 0 == 0 : wip_registry_unsafe must refuse without payload | OK |
| `test_wip_visibility.Documents.test_documents_name_the_limits_and_steps` | AssertionError: None is not true : README.md must describe or link to the coding cap | OK |
| `test_wip_visibility.Projection.test_board_and_inspect_show_the_same_state` | AssertionError: None != 'queued_for_wip_slot' : expected scheduler outcome queued_for_wip_slot | OK |
| `test_wip_visibility.Projection.test_readers_create_nothing` | AssertionError: None != 'fresh' : inspect must report a fresh store without writing | OK |

Preserved, pass before and after: `test_wip_visibility.Preserved.test_strict_scans_stay_clean`, `test_wip_visibility.Preserved.test_unset_cap_keeps_the_preferences_answer`, `test_wip_admission.Preserved.test_undeclared_and_linked_launches_are_not_counted` (64 tests, 61 new).

## Fixture corrections after the merge

All failures of the first Green run were mistakes in tests or wording. No production code changed after Blue's patch.

| Test | Correction |
| --- | --- |
| `Crashes.test_crash_at_each_boundary` | Its rows shared one machine. A reservation that was never sent returns to its ticket, which gets an offer (`design.md`, crash table), so the row now expects ticket, offer and wake instead of no use |
| `Crashes.release_crash` | `kind` of a `recover` action is `deliver_wake`. The message tag is still checked. The reference now says this |
| `History.test_historical_records_are_gated_at_their_next_transition` | One machine for each kind of record, and `stage` 2 in the queued answer |
| `Pausing.test_changed_host_and_rotation_keep_the_place` | A send to an existing thread has never carried `modelSelection`. The test reads batch and selection hash from the flow record |
| `Terminal.test_reconcile_and_duplicates_release_once` | The observation has the fields of a later run of the user |
| `Observing.test_unbound_recovery_schedule_allows_retirement_preflight` | `reasons` is a list of codes |

Older tests that needed a step which the contract requires. Their assertions are unchanged:

| Test | Added step |
| --- | --- |
| `test_cross_repo_groups.py`, `test_cross_repo_host.py` | Observe the end of the previous run before a choice or steer |
| `test_standing_groups.StandingGroups.test_K4_retained_worker_pause_can_still_be_resolved_manually` | `prepare --resolution` before `group complete` |
| `test_kerrigan.Registering.test_role_writers_race_a_start` | Pause at the flow record. `prepare` now writes the slot registry first |

## Suites on 085e704

79 modules in `.../`, one by one through the test gate. 78 passed. `test_kerrigan.py` failed once for the reason above and passed after the correction (31 tests). The shell, node and standalone suites of `CLAUDE.md` passed: workflow state, autonomous state, handoff, tri-plan, blind judging, CR state, CR context, CR standing, CR contributions, i18n, audit panel and the replay baseline.

The gate blocks whole-directory runs in Stage 2. In `model-settings`, `observability`, `recommendations`, `retry` and `benchmarks` the 13 modules that use the changed code passed. The others are left to the final gate of Stage 3: `model-settings/test_{bridge,personal_feedback,profiles,research}.py`, `observability/test_review_stats.py` and `retry/test_panel.py`.
