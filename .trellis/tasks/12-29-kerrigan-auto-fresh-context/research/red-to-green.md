# Red to Green record

Contract `c36e09e`. Red patch `73a0ca4`, applied as `b2fef20`. Blue patch `02d61c8`, applied as `d873638`. Both runs went through the test gate, one process for each class. Neither patch was changed after it was applied.

- Red run on `b2fef20`: 23 of 23 new IDs failed by assertion, with 39 failures over all subtests and no errors. Both preserved tests passed.
- Green run on `d873638`: 25 of 25 passed.

| ID in `test_kerrigan_refresh` | First failing assertion on the contract | Green |
| --- | --- | --- |
| `Compatibility.test_the_baseline_accepts_the_new_state` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_a_new_registration_drops_the_token` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_a_start_of_the_same_thread_keeps_the_token` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_a_token_counts_once` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_a_turn_of_the_baseline_delays_the_refresh` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_evidence_table` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_messages_that_prove_nothing` | None is not True : A due doorbell must clear context | pass |
| `Counting.test_the_read_of_an_ended_run_proves_nothing` | None is not True : A due doorbell must clear context | pass |
| `Doorbells.test_a_failed_request_rings_like_an_item` | None is not True : A due doorbell must clear context | pass |
| `Doorbells.test_an_unsent_doorbell_refreshes_again` | None is not True : A due doorbell must clear context | pass |
| `Doorbells.test_fresh_call_from_the_twelfth_turn` | None is not True : A due doorbell must clear context | pass |
| `Doorbells.test_repeats_return_the_same_call` | None is not True : A due doorbell must clear context | pass |
| `Pages.test_a_changed_item_comes_again` | None != '[kr 1 697a8138]' : Page needs its exact receipt | pass |
| `Pages.test_a_printed_page_does_not_come_again` | None != '[kr 12 9891c8db]' : Page needs its exact receipt | pass |
| `Pages.test_an_ended_request_confirms_a_printed_page` | None != '[kr 12 9891c8db]' : Page needs its exact receipt | pass |
| `Pages.test_an_uncertain_page_comes_again` | None != '[kr 13 ac54a3ec]' : Page needs its exact receipt | pass |
| `Pages.test_closed_records_of_all_kinds` | None != '[kr 2 3577fa06]' : Page needs its exact receipt | pass |
| `Pages.test_dismiss_confirms_a_printed_page` | None != '[kr 12 9891c8db]' : Page needs its exact receipt | pass |
| `Pages.test_receipts_that_confirm_nothing` | None != '[kr 1 697a8138]' : Page needs its exact receipt | pass |
| `Pages.test_two_pages_in_the_refreshed_run` | None is not True : A due doorbell must clear context | pass |
| `Preserved.test_answers_keep_their_rules_after_a_refresh` | passed (preserved behavior) | pass |
| `Preserved.test_normal_call_below_the_threshold` | passed (preserved behavior) | pass |
| `Resuming.test_a_manual_compaction_needs_no_token` | None != '[kr 12 9891c8db]' : Page needs its exact receipt | pass |
| `Resuming.test_a_project_named_after_the_refresh` | None is not True : A due doorbell must clear context | pass |
| `Resuming.test_the_first_turn_is_complete` | None is not True : A due doorbell must clear context | pass |

## Mutation checks

On the contract every ID stops at the missing receipt or at the missing `freshContext`, so the later assertions had not failed for their own reason. Each row changes one rule of the production code in a temporary copy of `d873638` and runs the named tests of Red.

| Changed rule | Caught by |
| --- | --- |
| `dismiss` and an ended `request` ignore the receipt (D2) | `test_an_ended_request_confirms_a_printed_page`, `test_dismiss_confirms_a_printed_page` |
| `dismiss` and an ended `request` drop the page without a receipt (D2) | `test_an_ended_request_confirms_a_printed_page`, `test_dismiss_confirms_a_printed_page` |
| `--shown` is ignored beside an own read (D3) | `test_evidence_table`, `test_two_pages_in_the_refreshed_run` |
| An unproven token is used up (D3) | `test_messages_that_prove_nothing`, `test_two_pages_in_the_refreshed_run` |
| The receipt never confirms in `turn` | `test_a_printed_page_does_not_come_again`, `test_closed_records_of_all_kinds` |
| The confirmation covers records that ended or changed after the page | `test_a_changed_item_comes_again` |
| Any author proves the token | `test_messages_that_prove_nothing` |
| A later message of the run proves the token | `test_messages_that_prove_nothing` |
| The epoch of the doorbell is not checked | `test_messages_that_prove_nothing` |
| The start of the run is not compared | `test_the_read_of_an_ended_run_proves_nothing` |
| A batch of an older version is not noticed | `test_a_turn_of_the_baseline_delays_the_refresh`, `test_the_baseline_accepts_the_new_state` |
| The token is never used up | `test_a_token_counts_once`, `test_evidence_table` |
| `publish` resets the count | `test_an_unsent_doorbell_refreshes_again` |
| A repeat follows the count | `test_a_failed_request_rings_like_an_item`, `test_repeats_return_the_same_call` |
| `start` drops the refresh data | `test_repeats_return_the_same_call` |
| A receipt counts inside a longer line | `test_receipts_that_confirm_nothing` |
| A receipt counts in any message | `test_receipts_that_confirm_nothing` |
| `open` leaves out a waiting item | `test_the_first_turn_is_complete` |

Two tests that were also named did not fail by assertion. This leaves no gap. Without the batch comparison the read of an ended run is still refused by its start time. Without the refresh data after `start`, `test_a_start_of_the_same_thread_keeps_the_token` ends with a `KeyError`.

## Mandatory guards of the design review

| Class | Test | State |
| --- | --- | --- |
| D2 | `Pages.test_dismiss_confirms_a_printed_page`, `Pages.test_an_ended_request_confirms_a_printed_page` | Red, then Green, two mutations caught |
| D3 | `Pages.test_two_pages_in_the_refreshed_run`, `Counting.test_evidence_table` | Red, then Green, two mutations caught |
| D1 | `Pages.test_closed_records_of_all_kinds` | Red, then Green |
| D4 | `Counting.test_messages_that_prove_nothing` | Red, then Green |
| D5 | `Counting.test_a_start_of_the_same_thread_keeps_the_token` | Red, then Green |
| D6 | `Counting.test_the_read_of_an_ended_run_proves_nothing` | Red, then Green |
| D7 | `Pages.test_receipts_that_confirm_nothing` | Red, then Green |
| D8 | `Resuming.test_a_project_named_after_the_refresh` | Red, then Green |
| D10 | `Doorbells.test_a_failed_request_rings_like_an_item` | Red, then Green |
| D11, D12 | `test_a_sent_answer_stays_visible`, the reply and the request suites | Unchanged and passing |

## Affected suites on `d873638`

Same runner and the same modules as in `baseline.md`, plus the new one. No test was skipped.

| Suite | Tests | Before | Result |
| --- | --- | --- | --- |
| `test_cross_repo_groups.py` | 41 | 41 | OK |
| `test_cross_repo_host.py` | 7 | 7 | OK |
| `test_cross_repo_unit.py` | 44 | 44 | OK |
| `test_cross_repo.py` | 67 | 67 | OK |
| `test_install.py` | 5 | 5 | OK |
| `test_kerrigan_delivery.py` | 26 | 21 | OK |
| `test_kerrigan_refresh.py` | 25 | new | OK |
| `test_kerrigan_replies.py` | 17 | 17 | OK |
| `test_kerrigan_requests.py` | 20 | 20 | OK |
| `test_kerrigan_unit.py` | 36 | 26 | OK |
| `test_kerrigan.py` | 31 | 31 | OK |
| `test_native_bridge_adoption.py` | 12 | 12 | OK |
| `test_native_bridge_authority.py` | 4 | 4 | OK |
| `test_native_bridge_capability.py` | 4 | 4 | OK |
| `test_native_bridge_contract.py` | 18 | 18 | OK |
| `test_native_bridge_fallback.py` | 4 | 4 | OK |
| `test_native_bridge_instructions.py` | 12 | 12 | OK |
| `test_native_bridge_lifecycle.py` | 16 | 16 | OK |
| `test_native_bridge_snapshots.py` | 15 | 15 | OK |
| `test_native_bridge_transport.py` | 12 | 12 | OK |
| `test_native_bridge_unit.py` | 83 | 83 | OK |
| `test_native_bridge_writes.py` | 15 | 15 | OK |
| `test_observation_isolation.py` | 3 | 3 | OK |

The Kerrigan part of `run_isolation_acceptance.py` passed: 12 runs, 0 failed. `replay.py verify-baseline` passed. `install-skills.sh` with a temporary `--target`, then `--check` and `--uninstall`, passed.

## Open

- The live check with several queued fresh messages in an isolated hub was not run. It needs an authorized isolated hub. The fixtures do not prove host behavior.
- With `/usr/bin/python3` (3.9.6) `test_kerrigan_unit.py` ends with errors on the contract and on the baseline code too: `wip/storage.py` uses `dict | None` in annotations. The file is outside the scope of this task.

## Review round 1

C1: an older hub version refuses the new options, so it never set the count back and every later doorbell cleared the context again. The message, the skill and the reference now send such a hub to `start`.

- Red, on the code of `0e160e8`: `Compatibility.test_an_older_hub_refreshes_once`, `Doorbells.test_fresh_call_from_the_twelfth_turn` and both wording tests failed by assertion on the missing sentence.
- Green: 26 of 26 refresh tests, 36 unit tests, 26 delivery tests and 3 isolation tests.

## Review round 2

C4: the C1 fix ran `start` before the first command that checks the epoch. A doorbell that waited while the user closed the hub would have opened it again. Now the plain `turn` comes first, and `start` follows only when it succeeds.

- Red, on the code of `375de36`: both older-hub tests, the literal message tests and both wording tests failed by assertion on the old order.
- Green: 27 of 27 refresh tests, 36 unit tests, 26 delivery tests and 3 isolation tests. The retired hub keeps the exact bytes of its state.

## Review round 4 (step-back)

C4 again: the check and the reset of an older hub stayed two commands. The user approved another rule (Kerrigan #63): a new doorbell is fresh only when a version with refresh support counted the latest turn. It replaces the approach of rounds 1 and 2, and no message sends a hub to `start`.

- Red, on `4ec41f3` (tests and contract only): the three older-version tests failed by assertion, and so did the literal message test. The other 23 refresh tests passed.
- Green, on `027c5ad`: 28 of 28 refresh tests, 37 unit tests, 26 delivery tests, 31 tests of `test_kerrigan.py` and 3 isolation tests.

## Review round 5

C4, the last part: on `superseded` for this same thread the skill and the reference still sent the hub to `start`. The user could close the hub between the two commands, and `start` would open it again. Now a `superseded` ends the handling of the message, and no message leads to `start`. This applies the rule of Kerrigan #63 and replaces the first answer to D13.

- Red, on the code of `3a74ddf`: `test_a_doorbell_of_an_earlier_epoch_opens_nothing`, both literal message tests and both wording tests failed by assertion on the missing or old sentence.
- Green: 29 of 29 refresh tests, 37 unit tests, 26 delivery tests, 31 tests of `test_kerrigan.py` and 3 isolation tests.

## Final branch

The branch was rebased onto newer versions of `main`, so the commits named above are from before the rebases. The patches are equal, except for the neighboring lines in the class list of `test_observation_isolation.py`, where both sides are kept.

- Red: the final `test_kerrigan_refresh.py` ran against the code before the feature (the contract commit) in a temporary worktree. All 27 tests of changed behavior failed by assertion, none with an error. The 2 tests of preserved behavior passed.
- Green: the same 29 tests pass on the final code.

The generated `research/plans/review-ledger.md` ends with an empty line, which `git diff --check` refuses, and the plan state is bound to its exact bytes. It is therefore no longer tracked. The commit that locks the plan has its content.
