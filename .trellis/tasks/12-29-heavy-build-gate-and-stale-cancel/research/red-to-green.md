# From Red to Green

Contract `9f21107`, Red `f354479`, implementation `5af3029`, final code and tests `761ec39`. After the implementation, five test files changed, so Red was proven again: the final integration tests ran on the code of the contract commit in a separate clone. There all 49 new Python IDs fail at the assertion below and the 12 kept IDs pass. On the branch 60 passed in the last complete run and the remaining one, a time limit under load, passed when repeated alone (see "Later findings"). The shell block `build obligations` in `test-t3-cr-state.sh` fails on the contract and passes on the branch.

The runs below were made before three rebases. The first one, onto `72cdf6d`, met only READMEs and `plugin.json` files.
The second one, onto `21fec6c`, met the idle pause of the autonomous patrol, which also changes `group_cli.py` and
`t3-flow.py`. Neither had a conflict. The third one, onto `0565908`, met the rotation of the coordinator lead. Both sides
added names to one list in `install-skills.sh`, and all of them stay. The commit IDs here are those after the third rebase.
`git range-diff` shows only other context lines in two commits, and the input tree of the Red tests is the same.

| ID | Contract stubs | Implementation | First failed assertion on the stubs |
| --- | --- | --- | --- |
| `test_build_evidence.BuildEvidence.test_build_pass_is_no_test_evidence` | Red | Green | `AssertionError: 0 != 1 : A passing archive must use build-only evidence` |
| `test_build_evidence.BuildEvidence.test_correction_needs_the_same_kind` | Red | Green | `AssertionError: 'CORRECTION_KIND_MISMATCH' not found in ''` |
| `test_build_evidence.BuildEvidence.test_failed_archive_is_satisfied_by_its_own_later_pass` | Red | Green | `AssertionError: None != 'build'` |
| `test_build_evidence.BuildEvidence.test_repo_wide_kinds_do_not_block_each_other` | Red | Green | `AssertionError: '--target-command' not found in 't3-test-gate: ALREADY_VERIFIED_FOR_HEAD: HEAD 94ad49337d24 al` |
| `test_build_evidence.BuildEvidence.test_status_and_projection_show_builds` | Red | Green | `AssertionError: 0 != 1` |
| `test_build_evidence.BuildEvidence.test_untyped_failure_refuses_build_through_every_writer` | Red | Green | `AssertionError: 'CORRECTION_KIND_MISMATCH' not found in ''` |
| `test_build_evidence.SharedObligations.test_fixtures` | Red | Green | `AssertionError: Lists differ: ['aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'] != []` |
| `test_heavy_build.HeavyAdmission.test_archive_and_release_forms_wait_for_the_final_gate` | Red | Green | `AssertionError: 0 != 42` |
| `test_heavy_build.HeavyAdmission.test_child_delegate_cannot_run_a_heavy_build` | Red | Green | `AssertionError: None != 'deny'` |
| `test_heavy_build.HeavyAdmission.test_free_commands_stay_free` | Green (kept) | Green |  |
| `test_heavy_build.HeavyAdmission.test_lease_use_deduplication_and_override` | Red | Green | `AssertionError: 2 != 1` |
| `test_heavy_build.HeavyAdmission.test_release_components_and_configuration_spellings` | Red | Green | `AssertionError: 'focused' not found in ('task-full', 'repo-wide')` |
| `test_heavy_build.HeavyAdmission.test_trusted_exemption_is_unchanged_for_host_and_child` | Green (kept) | Green |  |
| `test_heavy_build.HeavyPolicy.test_heavy_floor_beats_focused_patterns_and_custom_runners` | Red | Green | `AssertionError: 'non-test' != 'task-full'` |
| `test_heavy_build.HeavyPolicy.test_invalid_values_are_refused_like_the_other_lists` | Red | Green | `AssertionError: Regex didn't match: 'must be\|invalid regex' not found in 't3-policy: unexpected test-policy k` |
| `test_heavy_build.HeavyPolicy.test_patterns_append_from_user_and_pinned_project` | Red | Green | `AssertionError: 'non-test' != 'task-full'` |
| `test_heavy_build.HeavyPolicy.test_policy_without_the_new_keys_is_unchanged` | Green (kept) | Green |  |
| `test_heavy_build.HeavyPolicy.test_working_tree_cannot_change_the_pinned_policy` | Green (kept) | Green |  |
| `test_process_identity.Identity.test_claim_records_the_identities_of_its_own_child_only` | Red | Green | `AssertionError: None is not true` |
| `test_process_identity.Identity.test_direct_child_is_still_ended_by_abort_kill` | Green (kept) | Green |  |
| `test_process_identity.Identity.test_own_process_identity_is_exact_and_survives_exec` | Red | Green | `AssertionError: Regex didn't match: 'darwin-bsdinfo:\\d+\\.\\d{6}\\Z' not found in 'None'` |
| `test_process_identity.Proof.test_every_failed_proof_sends_no_signal` | Red | Green | `AssertionError: Lists differ: [] != [(200, <Signals.SIGTERM: 15>)]` |
| `test_process_identity.Proof.test_leader_and_member_rules` | Red | Green | `AssertionError: 'unknown' != 'owned-live'` |
| `test_process_identity.Proof.test_reused_and_legacy_records` | Red | Green | `AssertionError: 'unknown' != 'proven-gone'` |
| `test_process_identity.Proof.test_reused_record_is_kept_by_triggers_and_cleared_by_abort` | Red | Green | `AssertionError: 1 != 0 : t3-test-gate: ACTIVE_RUN_PROCESS_ALIVE: activeRun 09f67e66-a716-4452-9561-f92c15240b1` |
| `test_stale_run.Abort.test_lease_issued_during_an_abort_survives` | Red | Green | `AssertionError: [] is not true : Abort must reach the cancellation close checkpoint` |
| `test_stale_run.Abort.test_unproven_legacy_leader_survives_plain_abort` | Red | Green | `AssertionError: 'ACTIVE_RUN_UNVERIFIED' not found in 't3-test-gate: ACTIVE_RUN_PROCESS_ALIVE: activeRun 80ae0a` |
| `test_stale_run.Cancellation.test_executor_death_before_and_after_term_gives_one_record` | Red | Green | `AssertionError: ExecutorDied not raised` |
| `test_stale_run.Cancellation.test_history_keeps_the_last_twenty` | Red | Green | `AssertionError: 'retained' != 'cancelled'` |
| `test_stale_run.Cancellation.test_intent_first_beats_every_exit_code` | Red | Green | `AssertionError: 'retained' != 'cancelled'` |
| `test_stale_run.Cancellation.test_lock_contention_honors_deadline` | Red | Green | `AssertionError: 'retained' != 'incomplete' / ValueError: ACTIVE_RUN_PROCESS_ALIVE: pid=10058/pgid=10713 did no` |
| `test_stale_run.Cancellation.test_parallel_cancellers_and_late_settlement_write_one_record` | Red | Green | `AssertionError: 'retained' != 'cancelled'` |
| `test_stale_run.Cancellation.test_resisting_group_is_killed_within_the_limit` | Red | Green | `AssertionError: 'retained' != 'cancelled'` |
| `test_stale_run.Cancellation.test_settlement_before_the_intent_keeps_the_result` | Red | Green | `AssertionError: 'retained' != 'settled'` |
| `test_stale_run.Cancellation.test_timeout_wrapper_ends_with_its_descendants` | Red | Green | `AssertionError: 'retained' != 'cancelled'` |
| `test_stale_run.Cancellation.test_unproven_group_keeps_its_record_and_names_the_exit` | Red | Green | `AssertionError: 'ACTIVE_RUN_UNVERIFIED' not found in 't3-test-gate: ACTIVE_RUN_PROCESS_ALIVE: activeRun 267172` |
| `test_stale_run.Compatibility.test_baseline_abort_signals_before_its_refusal` | Green (kept) | Green |  |
| `test_stale_run.Compatibility.test_baseline_validator_names_the_new_keys` | Green (kept) | Green |  |
| `test_stale_run.Compatibility.test_install_check_finds_an_old_path` | Green (kept) | Green |  |
| `test_stale_run.Compatibility.test_old_states_load_unchanged` | Green (kept) | Green |  |
| `test_stale_run.Startup.test_background_child_does_not_delay_the_pass` | Green (kept) | Green |  |
| `test_stale_run.Startup.test_nothing_runs_before_the_attachment` | Red | Green | `AssertionError: 0 != 42 : ` |
| `test_stale_run.Startup.test_run_without_identity_starts_and_is_never_signalled` | Red | Green | `AssertionError: 'ACTIVE_RUN_UNVERIFIED' not found in 't3-test-gate: ACTIVE_RUN_PROCESS_ALIVE: activeRun 40f116` |
| `test_stale_run.Startup.test_spawn_errors_keep_kind_and_exit_code` | Green (kept) | Green |  |
| `test_stale_run_flow.NewerState.test_commit_unlock_and_run_without_manual_steps` | Red | Green | `AssertionError: 1 != 0 : A newer HEAD must unlock without manual abort: t3-test-gate: RUN_ALREADY_IN_PROGRESS:` |
| `test_stale_run_flow.NewerState.test_replacement_lease_survives` | Red | Green | `AssertionError: 'retained' != 'cancelled'` |
| `test_stale_run_flow.NewerState.test_same_state_refuses` | Green (kept) | Green |  |
| `test_stale_run_flow.NewerState.test_stage3_unlock_cancels_only_after_every_other_check` | Red | Green | `AssertionError: 1 != 0 : t3-test-gate: RUN_ALREADY_IN_PROGRESS: active run 7577fa2f-0bf6-4517-9160-252c5520206` |
| `test_stale_run_flow.NewerState.test_strict_final_gate_and_option_rules` | Red | Green | `AssertionError: 2 != 0 : t3-cr-state: verify-final-gate: unknown arg --allow-superseded-run` |
| `test_stale_run_flow.Pause.test_admission_waits_for_a_living_report` | Red | Green | `AssertionError: '{"event":"decision.required","evidenceRef[229 chars]":1}' != 'at:prepared'` |
| `test_stale_run_flow.Pause.test_crash_points_of_grouped_reports` | Red | Green | `AssertionError: 0 != 83 : The reporter must stop after preparing and before publishing` |
| `test_stale_run_flow.Pause.test_crash_points_of_ungrouped_reports` | Red | Green | `AssertionError: 0 != 83 : The reporter must stop after claiming and before writing its fence` |
| `test_stale_run_flow.Pause.test_each_report_kind_ends_the_run_and_the_lease` | Red | Green | `AssertionError: {'commandHash': '113334e89575c410e8342ed93da70312f8bd3daf78ce0a439b278a72e7c8030d', 'commandSu` |
| `test_stale_run_flow.Pause.test_every_recovery_caller_finishes_once` | Red | Green | `AssertionError: 0 != 83` |
| `test_stale_run_flow.Pause.test_legacy_lease_is_revoked_after_the_counter_moved` | Red | Green | `AssertionError: {'allowRepoWide': False, 'expiresAt': '2026-12-29T12:06:56Z', 'headSha': '5859cf51d1f58b1c8515` |
| `test_stale_run_flow.Pause.test_unused_lease_is_revoked_and_other_events_change_nothing` | Red | Green | `AssertionError: {'allowRepoWide': False, 'expiresAt': '2026-12-29T12:07:02Z', 'headSha': '438ef01da5cb055de857` |
| `test_stale_run_flow.PauseRights.test_claim_file_that_cannot_be_created` | Red | Green | `AssertionError: '[T3_PAUSE]' not found in '' : An unusable claim directory needs an actionable diagnostic` |
| `test_stale_run_flow.PauseRights.test_concurrent_reports_keep_the_living_holder` | Red | Green | `AssertionError: 0 != 1 : The checkpoint must expose the living holder` |
| `test_stale_run_flow.PauseRights.test_replays_never_open_a_pause` | Red | Green | `AssertionError: False is not true : The first report must reserve the ungrouped request` |
| `test_stale_run_flow.PauseRights.test_report_without_a_pause_gives_up_its_right` | Red | Green | `AssertionError: 'abort-run --kill' not found in ''` |
| `test_stale_run_flow.PauseRights.test_suspended_ungrouped_reports_keep_one_fence` | Red | Green | `AssertionError: False is not true : A validated pause must claim its request exactly once` |

## Failures of the first run on the implementation

Eight IDs failed. None of them was an error of the implementation, and no guard of the design was weakened.

| ID | Cause | Change |
| --- | --- | --- |
| `Pause.test_each_report_kind_ends_the_run_and_the_lease`, `Pause.test_every_recovery_caller_finishes_once`, `PauseRights.test_claim_file_that_cannot_be_created` | The fixture gave a state with the new keys to the baseline CLI, which refuses them by contract | The baseline gets a copy of the state without these keys. The recovery fixture uses the current CLI and ends it before it finishes the pause |
| `Pause.test_each_report_kind_ends_the_run_and_the_lease`, ungrouped | The test repeated a consumed ungrouped report and expected its old answer. The baseline refuses it as closed, and that is kept | The test expects the refusal and an untouched run |
| `Startup.test_nothing_runs_before_the_attachment` | Passes of earlier subtests in the same fixture were counted | Compare with the state before the subtest |
| `Abort.test_unproven_legacy_leader_survives_plain_abort` | `startedAt` was before the last boot, which proves the end of the run | A few seconds before the leader, in the same boot |
| `Abort.test_lease_issued_during_an_abort_survives`, `PauseRights.test_suspended_ungrouped_reports_keep_one_fence` | The work of the fixture inside a checkpoint, or the load of the machine, used up the time limit | A clock that only waiting moves forward |

Four mutations of the implementation in separate clones are detected by the changed tests: a fence that an ungrouped report reads again, a claim file that is opened although it exists, a group without identity that counts as gone, and a cancelled run that drops a newer lease.

## Later findings

- **Fixed in the code:** a start identity on macOS had fewer than six digits of microseconds for about one process in ten, and `Identity.test_own_process_identity_is_exact_and_survives_exec` then failed. The value is now padded. 150 of 150 sampled identities have six digits.
- **Fixed in the tests:** three more tests counted the work of the fixture inside a checkpoint against the limit of six seconds. They use the same clock now.
- **Sensitive to load:** `Cancellation.test_lock_contention_honors_deadline` measured 2.035 s against its limit of 2.0 s in the last complete run, at a load of about 150, and passed alone after it. Twelve measured returns were between 1.58 and 1.62 s. The limit stays.
- **Not an error:** `test_pr14_review_regressions` in `test_test_gate` fails if the test runner itself is started with `SIGINT` ignored, as a shell does for a background job. The code before the implementation fails in the same way. Both pass with the default signal setting.

## Affected suites

macOS, with a load between 150 and 450 from other work. The code equals `5af3029` in all of them. The later change of one line, the six digits above, was followed by the five new files and `test_stale_run_unit`, `test_test_gate`.

| Suite | Result |
| --- | --- |
| `test-t3-cr-context.sh` | OK |
| `test-t3-cr-standing.sh` | 54 passed, 0 failed |
| `test-t3-workflow-state.sh` | 126 passed, 0 failed |
| `test_build_correction` | 10 tests, OK |
| `test_build_documents` | 1 tests, OK |
| `test_build_outputs_unit` | 120 tests, OK |
| `test_build_registration` | 24 tests, OK |
| `test_build_settlement` | 13 tests, OK |
| `test_drift` | 2 tests, OK |
| `test_flow` | 25 tests, OK |
| `test_groups` | 16 tests, OK |
| `test_heavy_build_unit` | 12 tests, OK |
| `test_install` | 5 tests, OK |
| `test_invocation_error` | 7 tests, OK |
| `test_observation_isolation` | 3 tests, OK |
| `test_peer_inquiry` | 37 tests, OK |
| `test_peer_inquiry_release` | 14 tests, FAILED (failures=2) |
| `test_peer_inquiry_unit` | 80 tests, FAILED (failures=2, skipped=1) |
| `test_policy` | 20 tests, OK |
| `test_project_groups` | 3 tests, OK |
| `test_reconcile` | 11 tests, OK |
| `test_stale_run_unit` | 22 tests, OK |
| `test_stop_guard` | 2 tests, OK |
| `test_test_gate` | 15 tests, OK |
| `test_transport` | 4 tests, OK |
| `test_wip_flow` | 15 tests, OK |
| `test-t3-cr-state.sh` | 54 passed, 0 failed and 144 passed, 0 failed (1724 s) |
| `replay.py verify-baseline` | OK |
| `install-skills.sh` of both plugins with a temporary `--target`, `--check`, `--uninstall` | OK |
| `run_isolation_acceptance.py` for `test_heavy_build`, `test_build_evidence`, `test_process_identity`, `test_stale_run`, `test_stale_run_flow`, `test_heavy_build_unit`, `test_stale_run_unit`, `test_observation_isolation` | One failure in `test_process_identity`, OK after the fix above. All others OK |

The four failed peer-inquiry tests (`Racing.test_lockfile_staged_before_the_action`, `Recovering.test_stop_while_releasing_is_never_repeated`, `Releasing.test_a_holder_that_survives`, `Releasing.test_another_stream_that_names_the_worktree`) end with `time_budget` or a missed barrier. Three passed on the first repetition alone. The first one failed twice more at a load of about 400, also on the code of the contract, and passed at 220. This branch does not change `inquiry/`. In the baseline runs the same two files failed in the same way under load. `test-t3-cr-state.sh` passed before the contract (54 and 143 checks, 1540 s).

Linux (container, kernel 6.12, Python 3.12, no Xcode): `test_process_identity` 7, `test_stale_run` 19, `test_stale_run_flow` 17 and `test_stale_run_unit` 22 tests, all OK. All four were repeated on `761ec39`, also because a fixture with a start one minute in the past failed on a virtual machine that had just booted.

Not run in this stage: the full list of `CLAUDE.md` on one final commit. It belongs to the final gate of Stage 3.

## Review of Stage 3

The reviews found defects that the tests above did not cover. The regression tests are in the unit files, and each failed on the code before its fix. Two Red-owned files changed, and both were replayed on the contract stubs:

- `fixtures/build_obligations.json` has two new rows for corrections of both kinds that share a suite. On the stubs, `test_build_evidence.SharedObligations.test_fixtures` and the shell block `build obligations` still fail, now also for the first new row. On the code before the fix, the first new row failed in both resolvers.
- `ObservedSystem` in `test_process_identity.py` also answers the new question for the start identity and the group of a process, so that its invented IDs never reach the system. The same IDs fail on the stubs as before.

The later rounds changed no Red-owned file. Their regression tests are `Reports`, the classes for wrapper options, evidence kinds and missing `ps` lists, and `ReadingKeys` and `RecordedByHand` in the unit files. The last two belong to a redesign that the user chose after the same topic had come back four times: `read_command` tells what a command is, and `parse_final_gate_invocation` only decides if a managed run may start it.
