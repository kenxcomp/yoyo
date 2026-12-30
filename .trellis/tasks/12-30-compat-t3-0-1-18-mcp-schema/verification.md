# Verification of Stage 2

Implementation: `4aec40d4` and `fbc88c3f`. Tests: `1daf579c`, `7e4fa7ff` and `78e3e06a`. Docs: `f8b99bce`. These are the commits after the rebase of Stage 3.

## Red to Green

- The 59 IDs of `tdd-contract.md` ran on the old production code: 45 fail on their assertions and 14 pass, with no error. After the test corrections below they ran there again, with the same result for each ID.
- All 59 pass on the result. The last edits after that run touched only `tests/retirement_support.py`, and the three modules that use it passed again.
- Three IDs that the contract lists as `new` already pass on the old code and count as `kept`: `WorkerBinding.test_a_compact_launch_message_binds_the_worker`, `TidyPlans.test_a_settled_worker_in_a_manual_group_stays`, `CompactRetirement.test_a_row_that_contradicts_its_read_blocks`.

## Failures on the way

| Failure | Cause | Correction |
| --- | --- | --- |
| `InquiryMessages.test_bad_provenance_is_no_inquiry_and_no_answer` | Implementation. `collect` accepted an answer with a sender, author or creation source of a wrong type (I-1) | `is_local` applies the type rules of the provenance fields. The marked question follows them too. Two unit guards, which fail without it |
| `ProjectNames.test_a_contradicting_read_is_refused` | Test. It took the placeholder `ID` of the phrase literally | The phrase names the project |
| `Envelopes.test_compact_pages_make_a_complete_envelope` | Test. The archived sample had no archive time | The sample has one |
| `Envelopes.test_an_unusable_file_names_its_threads` | Test. It expected two valid rows that differ to void the file. The design voids only an invalid file | Both rows stay in the envelope, and `place` answers `listing_conflict` in both orders |
| `RetirementConfirmation.test_a_compact_confirmation_is_accepted` | Test. It used a second code for one showing of the plan, which the full form refuses as well | The plan is shown again |
| `test_lead_rotate_races.LateWrites.test_callers_pass_the_live_lead`, two tests of `test_retirement_blockers` | Fixture. A page of all projects named one project beside rows of another | The page project is null, as the host sends it |

## Mandatory guards

Each guard fails without its rule and passes on the result.

| Class | Guard |
| --- | --- |
| D6 | `test_sidebar_unit.RefusedEvidenceTest`, `test_sidebar_tidy.Tidy.test_a_refused_listing_blocks_tidy_and_every_item_command` |
| D1 | `test_cross_repo_unit.NameTests.test_a_matching_title_waits_for_an_open_identity`, `OpenNames.test_every_command_waits_for_the_open_identity` |
| D4 | `test_sidebar_unit.HostFormsTest.test_a_compact_plan_has_nothing_that_newer_work_could_forbid`, `test_a_settled_worker_alone_in_a_manual_group_stays_there` |
| D7 | `test_lead_rotate_unit.Evidence.test_the_launch_item_shows_its_source_in_both_forms` |
| D2 | `test_host_response_unit.ListingRows.test_each_surviving_marker_keeps_the_missing_fields_unknown`, `Messages.test_each_surviving_marker_keeps_the_missing_source_unknown` |
| D5 | `test_sidebar_unit.HostFormsTest.test_a_shown_archive_gets_no_call`, `test_an_archived_thread_is_no_member_of_its_group`, `test_an_older_envelope_is_no_conflict` |
| D8 | `test_peer_inquiry_unit.Gates.test_a_malformed_or_reduced_read_proves_no_state` |
| D9 | `test_sidebar_unit.HostFormsTest.test_a_higher_run_count_alone_does_not_block_an_unarchived_worker` (kept behavior) |

## Suites

Every module of `tests/` ran by itself through the test gate and passes, the native bridge included. Two tests are skipped on this machine. The suites `model-settings`, `recommendations`, `observability`, `retry` and `benchmarks`, the panel test in Node, the three shell suites and `replay.py verify-baseline` pass. The isolation run of the six new modules has 12 runs without a failure or an uncovered entry point. Install, `--check` and `--uninstall` pass on a temporary target.

The suites that use neither the message decoder nor the inquiry ran on `7e4fa7ff`. All others ran on `f8b99bce`, and each module that uses the corrected retirement fixture ran again with it. All of these runs were before the rebase, on the same patches.

Read-only answers of a T3 Code 0.1.18 host match `research/host-schema.md`, and samples of that shape gave the expected answers of `t3-cross-repo.py` and `t3-sidebar.py envelope`.

## Notes for the code review

- The note of `listing_conflict` still says that the listing has two different rows. The code now also covers a thread that a refused file names. The contract keeps existing phrases.
- A listing option of the sidebar also accepts an array of pages. The reference says so.
- `messages.marked_runs`, `_showing` and `final_reply` check no source types, as before.
- `crossrepo/guard.py` has 501 lines, as before this change.

## Rebase before the code review

The branch moved from `13202b41` to `6e2ff1ad`, which has the automatic fresh context of Kerrigan. The class list of `tests/test_observation_isolation.py` had the only conflict, and both sides stay. `git range-diff` shows no other change of a patch.

The new readers of `kerrigan/replies.py` take their messages from `retirement.messages.parse`. `tests/test_host_compat_refresh.py` proves this through the real command. With the production code of `6e2ff1ad` a compact doorbell counts as turn 13 and refreshes nothing, and only that case fails. On this branch a compact doorbell and a compact receipt prove the refresh, and one of an unproven source does not.
