# Stage 2 test contract

Authority: `prd.md`, then `design.md`, then `implement.md`. This file freezes names, ownership and fault injection so that Red and Blue can work apart. It adds no behavior.

## Files

| Owner | Paths |
|---|---|
| Red | `plugins/t3-workflow/retry/test_sparse_checkout.py` |
| Blue | `plugins/t3-workflow/retry/snapshots.py`, `plugins/t3-workflow/retry/store.py`, `plugins/t3-workflow/retry/test_sparse_unit.py`, `plugins/t3-workflow/tests/test_observation_isolation.py`, `plugins/t3-workflow/skills/t3-retry/SKILL.md` |

All other files stay frozen. Red uses one test class, `SparseCheckout(unittest.TestCase)`. Blue uses `SparseUnit(unittest.TestCase)`. In both, `isolate_home(self)` from `home_isolation` is the first statement of `setUp`. Blue adds both files to `HELPER` in the isolation guard. The guard passes only after both patches are merged.

## Stable surface

Red drives `RetryStore` (`create_snapshot`, `plan_session`, `bind_candidate`, `session_diffs`, `resolve_session`, `cleanup_session_worktrees`, `load`) and reads results with Git plumbing: `git show`, `ls-tree`, raw `diff-tree`, `ls-files -v`, `rev-parse`. `snapshots.index_tree_sha_of` may be called for the compatibility check.

Existing session fields keep their names and meaning: `resultRef`, `resultSha`, `postCleanupRef`, `postCleanupSha`, `snapshotError`, `worktreePath`, `pendingResolution`. No new field is part of the contract. Deferred cleanup never moves a `-post` ref that exists (amendment in `design.md`). After a repeated resume, the earlier `-post` capture is `<ref>^2^2` in a checkout with HEAD.

## Fault injection

Red uses only these means, and Blue keeps them working:

- a `git` wrapper script in a temporary directory at the front of `PATH`, which fails or changes one subcommand and otherwise starts the real Git. Production code starts `git` by name.
- real file system states: modes, directories, symlinks, nested repositories.
- `unittest.mock.patch` on `retry.store.remove_worktree`, `retry.store.pin_snapshot_ref`, `RetryStore._write`, `os.lstat` and `os.walk`. Blue keeps `remove_worktree` and `_write` as the single call points for removal and session save. If the implementation pins a `-post` ref by another function, a failed pin is injected with the Git wrapper on `update-ref`.

Do not patch any other private name. Tests that need missing read permission skip when run as root.

## Test IDs

All IDs have the prefix `test_sparse_checkout.SparseCheckout.`. Matrix cases are subtests of the named test. Red reports for each ID whether it fails on the baseline for the intended assertion or passes there as a regression guard.

- AC1, AC3: `test_excluded_edit_reaches_diff_result_and_cleanup_capture`, `test_stale_stat_edit_is_captured_with_set_and_cleared_bit`, `test_historical_result_keeps_identity_and_rescued_bytes_go_to_post`, `test_missing_or_wrong_result_ref_is_pinned_again`, `test_session_link_is_saved_before_removal`, `test_partial_removal_keeps_rescued_bytes_reachable`, `test_unsaved_second_cleanup_capture_is_linked_on_retry`, `test_cleared_pending_record_keeps_rescue_link`, `test_abandoned_adoption_links_existing_rescue_ref`, `test_repeated_full_checkout_cleanup_keeps_fields_and_staged_parent`, `test_repeated_resume_chains_the_earlier_capture`
- AC2: `test_excluded_addition_is_captured_and_ignored_addition_is_not`, `test_snapshot_and_planning_succeed_with_excluded_addition`
- AC4: `test_absent_excluded_entries_are_never_deletions`, `test_in_cone_deletion_is_recorded_next_to_absent_entries`, `test_missing_index_keeps_excluded_entries`, `test_staged_changes_and_intent_to_add_are_exact`
- AC5: `test_main_snapshot_captures_hidden_changes_without_side_effects`
- AC6: `test_unrelated_adoption_keeps_and_backs_up_hidden_bytes`, `test_overlapping_hidden_edit_is_never_overwritten`, `test_retry_after_unwritten_adoption_backs_up_newer_hidden_edit`
- AC7: `test_excluded_edit_and_addition_are_adopted_and_classified`, `test_apply_check_failure_leaves_absent_target_and_parents_untouched`, `test_write_failure_restores_leaf_and_keeps_existing_empty_parent`, `test_write_failure_after_parent_creation_is_exact_or_uncertain`
- AC8: `test_unrepresentable_deletion_is_refused_before_first_write`, `test_representable_deletions_are_adopted`
- AC9: `test_probe_error_retains_candidate`, `test_unreadable_directory_retains_candidate`, `test_rules_failure_refuses_only_undecidable_entries`, `test_rules_failure_with_empty_directory_at_in_cone_file_is_refused`, `test_nested_scan_error_retains_candidate`, `test_capture_or_pin_failure_retains_and_healthy_sibling_is_cleaned`, `test_obstructions_and_gitlinks_follow_presence_table`, `test_rollback_retains_candidates_with_local_files`, `test_harmless_counterparts_still_succeed`
