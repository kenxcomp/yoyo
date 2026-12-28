# TDD contract: build output lifecycle and disk audit

Frozen with `plugins/t3-workflow/references/build-outputs.md` (commands, fields, codes). `design.md` gives the rules and reasons. Where the two differ in form, the reference wins. Paths are relative to `plugins/t3-workflow/`.

## 1. Interpretation of the design

- `scripts/t3-flow.py` passes `build-root`, `build-outputs` and `disk-audit` to `buildoutputs/cli.py` before its own parser. This wiring is done and frozen. The stub answers `{"outcome": "not_implemented"}` with exit code 0, and Blue replaces it.
- The state script finds the ID of a managed root in the third component below `~/.t3/scratch/build/v1`, so it needs no knowledge of the repository name.
- `--renew` may use an additional internal option of the state script.
- `buildOutputCheck` is stored in the `cleanupIntent` of the group record.
- `correctionAttempt`, `cleanupRunHistory`, `correction` and `buildOutputCheck` are keys of `cleanupIntent`. `cleanupRunHistory` holds objects with at least `runId`, `attempt` and `receiptDigest`.

## 2. Points that tests rely on

- New Python code calls `os.scandir`, `os.lstat`, `os.rename` and `time.sleep` through their modules. The scan child is started without `-I`, `-S`, `-E`, and inherits `PYTHONPATH`. Tests replace these functions with a `sitecustomize.py`, for example to block one path or to end the process.
- The move of the refused receipt is one `os.rename` to its final name. The group record is written after it through `atomic_write_json`.
- Tests hold the real lock files: `<git-dir>/t3-workflow-state.lock` and those of the group. They use `flock`.
- The state script is started by its absolute path beside `scripts/t3-flow.py`.
- Limits are module constants: `TOTAL_SECONDS = 10`, `ROOT_SECONDS = 2`, `MAX_ENTRIES = 250_000` in `buildoutputs/scan.py`.
- Tests set `HOME` to a temporary folder. Global Git configuration comes from the fixture.
- A test compares warnings by the prefix `[T3_BUILD_OUTPUT]` and by the paths that they contain, not by their wording. A warning about a missing `-derivedDataPath` with an unknown platform contains `build-root`.
- `authorizedMessage` contains the marker, the path and code of each finding, the attempt number and the absolute path of `t3-flow.py`. With an `inputDigest`, it contains `report-only`.
- The size threshold of 50,000,000 bytes counts allocated blocks. Fixtures write real data.

## 3. Test IDs

New behavior, Red on the baseline. IDs are `<module>.<class>.<method>`.

`test_build_registration.Rows`
- `test_optional_keys_and_invalid_values`
- `test_merge_keeps_omitted_keys_and_matches_aliases`
- `test_finished_rows_are_preserved_until_reopened`
- `test_evidence_never_becomes_cache`
- `test_if_absent_only_adds_to_the_expected_state`
- `test_lock_wait_is_limited`
- `test_every_new_state_has_its_own_root_id`
- `test_new_rows_in_foreign_roots_are_refused`

`test_build_registration.Root`
- `test_same_key_gives_the_same_registered_path`
- `test_delegate_gets_its_own_folder_in_the_host_state`
- `test_unproven_content_is_refused_and_renewed`
- `test_completed_host_until_a_cleanup_starts`

`test_build_registration.Hook`
- `test_flags_forms_and_directories_are_registered`
- `test_delegate_build_goes_to_the_host_state`
- `test_registered_path_is_the_path_the_command_receives`
- `test_missing_derived_data_path_is_warned`
- `test_second_folder_for_one_key_is_warned`
- `test_protected_targets_are_never_registered`
- `test_wrapper_registers_what_it_executes`
- `test_build_into_a_cleaned_path_is_warned`

`test_build_registration.Approval`
- `test_hook_row_keeps_and_manual_change_voids_an_approval`

`test_build_settlement.Findings`
- `test_unexplained_folder_at_the_threshold`
- `test_empty_registry_with_a_filled_root`
- `test_every_row_needs_a_true_disposition`
- `test_contradictions_and_missing_reasons`
- `test_unproven_root_is_never_scanned`
- `test_draft_and_verdicts`

`test_build_settlement.Settling`
- `test_complete_receipt_settles_as_verified`
- `test_busy_and_evidence_outputs_are_kept`
- `test_registry_changes_during_the_check`
- `test_unfinished_scan_is_never_verified`
- `test_too_many_outputs_settle_as_unverified`
- `test_skipped_and_damaged_cases_are_named`

`test_build_correction.Correcting`
- `test_refused_receipt_is_corrected_and_settled`
- `test_late_and_repeated_calls_change_nothing`
- `test_stop_between_move_and_commit_is_recovered`
- `test_refused_receipt_no_longer_counts`
- `test_run_without_a_receipt_opens_the_next_attempt`
- `test_limit_and_its_extension`
- `test_local_remote_legacy_task`

`test_build_correction.Retiring`
- `test_grouped_retirement_continues_after_a_correction`
- `test_restored_receipt_continues_and_malformed_receipt_halts`
- `test_exhausted_correction_halts`

`test_disk_audit.Auditing`
- `test_every_category_in_two_repositories`
- `test_category_of_each_state_and_intent`
- `test_replaced_state_is_never_settled`
- `test_nothing_is_changed`
- `test_sizes_count_each_byte_once`
- `test_time_limit_gives_a_partial_result`
- `test_damaged_records_only_give_notes`
- `test_text_output_names_the_same_rows`

`test_build_documents.Documents`
- `test_guides_name_the_new_steps`

Preserved behavior, green before and after:

- `test_build_registration.Preserved.test_three_field_rows_and_plain_commands`
- `test_build_registration.Preserved.test_unmanaged_and_cleaned_up_worktrees_are_ignored`
- `test_build_registration.Preserved.test_decisions_do_not_depend_on_registration`
- `test_build_settlement.Preserved.test_old_receipts_and_finished_settlements`
- All existing suites

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_build_*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_disk_audit.py'
```

A test may cover several cases with subtests. It must fail on the baseline by an assertion and not by an error in the fixture. The guards of `implement.md` that need internal functions belong to Blue in `tests/test_build_outputs_unit.py`.

## 4. Documents

- `skills/t3-task-cleanup/SKILL.md`, `skills/t3-branch-dispatcher/SKILL.md`, `references/communication.md` and `references/coordinator-cleanup.md` name `correct_receipt`. The first also names `build-outputs`.
- `references/coordinator-templates.md` names `build-root`.
- Both plugin READMEs and both root READMEs name `disk-audit`. Both plugin READMEs link `references/build-outputs.md`. `docs/agent-architecture.md` names `buildOutputs`.
- `scripts/install-skills.sh --check` fails if a file of `buildoutputs/`, `communication/cleanup_correction.py` or `references/build-outputs.md` is missing.

## 5. File ownership

| Owner | Files |
|---|---|
| Red | `tests/build_output_support.py`, `tests/test_build_registration.py`, `tests/test_build_settlement.py`, `tests/test_build_correction.py`, `tests/test_disk_audit.py`, `tests/test_build_documents.py` |
| Blue | `buildoutputs/`, `communication/{cleanup_correction,state,contracts,group_receipts,group_commands,group_cli,transport,groups,group_store}.py`, `policy/test_gate.py`, `scripts/{t3-test-gate.py,t3-workflow-state.sh,test-t3-workflow-state.sh,install-skills.sh}`, `retirement/{execute,phases,direct,facts,plan}.py`, `references/{workflow-state.schema.json,group-cleanup-receipt.schema.json,communication.md,coordinator-cleanup.md,coordinator-templates.md}`, `skills/{t3-task-cleanup,t3-branch-dispatcher}/SKILL.md`, `README.md`, `README_CN.md`, the two root READMEs, `docs/agent-architecture.md`, `tests/test_build_outputs_unit.py`, `tests/test_install.py` |
| Host, frozen | `references/build-outputs.md`, `scripts/t3-flow.py`, this contract, all other files |

Blue extends `scripts/test-t3-workflow-state.sh` and `tests/test_install.py` only with new cases. `kerrigan/` does not exist on this branch and belongs to a parallel task.
