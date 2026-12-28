# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Effective PRD**: `23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Dirty Since Step-Back**: `2` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`e5a7f55a9170ff1cf32a700f3258bba804d53440465c48c07c8b3f7c6378c983`, prd=`23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`90e3b95d091d3aacfaf9d9a5f431e982f798f9d5d6be53d15c3feb1a39c32026`, prd=`23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`93692470a78caaa9e377ee5eeade4b8e9ddd429c13e20195964b934242ad48be`, prd=`23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`4d2717c5c9a187a402d28cc6fb44234e891dd72cd1c8a692a07739ca9d737793`, prd=`23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`89b542f30f715354c3f3f7888837275c52d13fa18091f71626072b6b10a92f8e`, prd=`23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`
- **Round 6** (`incremental` / `incremental`): verdict=`dirty`, design=`08344a9041892db4f4bb95651d54bce2364c8b91372d0469c377a3478f9b120b`, prd=`23aeb6348faf4924a4ebd221e9ad7d0d9647e3dd0edaf1e24daba6f83dd507ee`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Prove capture reads protected files whose cached stat data still matches
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The prior disposition reconciled the nonzero-exit rules. It did not account for the new fallback feeding the same excluded classification into the structural presence table. A successful lstat is insufficient to establish that classification is harmless.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Clearing skip-worktree and disabling fsmonitor leave Git's ordinary stat cache intact. An excluded file can contain different bytes while its cached size and modification time still match. With ctime checking disabled and a non-racy timestamp, Git can reuse the old blob. A residual status check can agree with that stale result, and a valid ref can then authorize deletion of the only working copy.
- **Disposition Note**: Step-back assessment. Common cause: one excluded status decided both the re-read and the protection, and presence was defined in several places. Simplified: step 3 gives each entry one class, all later steps and the deletion preflight read only this class, and the check-rules fallback only widens the re-read. It never protects an entry and it fails if an unflagged entry is missing, including an empty directory at a file path, or obstructed. No probe, message rule or Git call was added. D7 keeps its four checks and needs only runtime proof. D2 keeps the projected apply base, and the rollback now compares parents as well as leaves, which its implementation checks prove. The remaining evidence is the matrix of class, bit, rules and check-rules result in real repositories.
- **Codified**: `I-3` | guard=`retry/test_sparse_checkout.py::test_stale_stat_edit_is_captured_with_set_and_cleared_bit`

### D2 [SHOULD_FIX] **[RECURRING]** — Preimage materialization rollback in adopt_worktree conflicts with existing ownership check and parent pruning
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `revision_induced` — The Round 2 simplification eliminated check-phase preimage writes, so the codified D2 guard (test_apply_check_failure_leaves_absent_target_and_parents_untouched) and AC7 (design.md:89) only exercise the check-phase path and never enter the mid-write rollback loop at snapshots.py:884-896. An implementation that omits recording pre-existing parents alongside pre_disk (design.md:62) would still pass AC7 while violating I-8 during a mid-write rollback.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: The design instructs adopt_worktree to inspect target preimages after a check-phase apply failure that materialized an absent sparse preimage, and to 'Restore only demonstrably owned changes using the existing exact disk restoration logic and preserve any pre-existing parent directories.' Two existing mechanisms in retry/snapshots.py directly break this contract. First, the ownership check at snapshots.py:872-881 only treats a changed target as owned when cur[0] == 'missing' or _disk_entry_matches_target(top, rel, cur, fm2, fs2) matches the post-apply target blob (fm2, fs2). When git apply --index materializes an absent preimage during check_preimage (git/v2.54.0/apply.c:3869-3884) and a later target fails validation (for example, an empty directory at a second target path or an external edit before pre_disk), the disk file contains the old preimage (fm1, fs1), not (fm2, fs2). Existing ownership logic misclassifies it as a foreign target, refuses rollback, leaks the materialized file on disk, and leaves pendingResolution stranded as uncertain. Second, pre_disk at snapshots.py:847-850 records only leaf target entries and _restore_disk_entry at snapshots.py:652-658 unconditionally calls parent.rmdir() up to top, which deletes pre-existing empty parent directories (such as an existing empty out/ directory), while the post-restore check at snapshots.py:893-896 only re-checks leaf pre_disk entries.
- **Disposition Note**: Keep I-8 backed by both check-phase and mid-write parent-preservation tests in plugins/t3-workflow/retry/test_sparse_checkout.py, and verify during implementation that _restore_disk_entry stops parent pruning at pre-existing parent directories captured alongside pre_disk. | Extend the I-7 and I-8 adoption regression with a failure after parent creation and before leaf creation. Assert parent presence, leaf state, real index bytes, pending state and backup reachability together.
- **Codified**: `I-8` | guard=`retry/test_sparse_checkout.py::test_apply_check_failure_leaves_absent_target_and_parents_untouched`

### D3 [SHOULD_FIX] — Keep intent-to-add entries out of the protected absence set
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design treats every excluded stage-zero index record as indexed content to preserve. An intent-to-add entry appears in that inventory with an empty-blob object ID, while write-tree deliberately omits it. An absent intent-to-add placeholder therefore makes the planned tree verification fail or invent content. The same distinction determines whether an adoption deletion would actually be resurrected.
- **Disposition Note**: I-2 protects only entries in the staged tree. The deletion preflight uses the same condition. Intent-to-add cases are in AC4 and AC8. The prototype confirmed that an absent placeholder stays out of the tree and a present one is captured.

### D4 [SHOULD_FIX] — Define ownership of an existing backup when retrying an unwritten adoption
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: An interruption can leave a pinned backup with writeStarted=false. A matching retry is classified as unwritten and uses the same backup ID. The existing adoption path unconditionally updates that ref to a fresh capture. If hidden destination bytes changed after the interruption, the retry replaces the original backup that I-7 promises to preserve. A pre-mutation refusal can also delete the reused ref.
- **Disposition Note**: Ownership is defined in I-7. The backup is immutable once writeStarted is set. The replay path that calls adopt_worktree again is reachable only for state unwritten (snapshots.py:759-762, store.py:699-740), so nothing was overwritten and a fresh backup of the live checkout is required by R5. Freezing the earlier backup would leave newer hidden edits out of the backup. The refusal path may drop the ref because the checkout was never written. AC6 covers the retry with a changed hidden file.

### D5 [SHOULD_FIX] **[RECURRING]** — Make a rescued post-cleanup snapshot discoverable after interruption
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Recovering the fixed ref during deferred cleanup and pending resume handles a failed save while those paths remain active. A pre-mutation refusal takes the next attempt out of pending resume, and abandoning pending adoption also bypasses post mode. The design does not explicitly require recovery before either path can remove the candidate.
- **Rounds Seen**: 1, 5, 6
- **Pattern**: Deferred cleanup pins the rescued tree and only updates the candidate fields in memory before deleting the directory. A failed state write or interruption after removal leaves the Git ref reachable but the saved session pointing only to the old, incomplete result. Repeating cleanup takes the missing-directory branch and can finish without restoring the link to the rescued data.
- **Disposition Note**: Confirmed in store.py:625-631, 767-776 and 828-836: the ordinary path never looked at the -post ref. Link recovery is now the first action of the one function that all candidate snapshots use, independent of the capture mode, so no path list has to be kept complete. The disk content of a second attempt is still captured as before.
- **Codified**: `I-5` | guard=`retry/test_sparse_checkout.py::test_unsaved_second_cleanup_capture_is_linked_on_retry`

### D6 [SHOULD_FIX] — Active sparse flag without a pattern file turns a working full checkout into a permanent capture failure
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design selects the active-sparse path from core.sparseCheckout alone, then always runs `git sparse-checkout check-rules -z` and reports unavailable or unreadable rules as a capture failure. Git's own semantics differ when the pattern file is absent: path_in_sparse_checkout accepts every path if the patterns cannot be loaded, so the checkout is full. The check-rules command instead dies with 'unable to load existing sparse-checkout patterns'. The design does not separate an absent file (known meaning: nothing is excluded) from a file that exists but cannot be read (uncertain, must refuse).
- **Disposition Note**: A missing pattern file excludes nothing. Any other inspection error refuses. check-rules now runs only for absent entries without a skip-worktree bit. The no-pattern-file case is a required harmless counterpart.

### D7 [SHOULD_FIX] **[RECURRING]** — Post-staging completeness gate does not define which residuals and diagnostics are benign
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The previous design explicitly required the candidate-only nested Git scan to surface traversal errors on the sparse-sensitive path. The revision keeps the existing helpers and supplies a narrower refusal list, which leaves their silent os.walk failure path uncovered.
- **Rounds Seen**: 1, 2
- **Pattern**: Step 6 tells the capture to inspect collection diagnostics, check for residual visible changes and refuse on evidence of incompleteness even when Git returns zero. It never defines the refusing set. Normal successful captures leave both kinds of signal. A dirty submodule stays modified after `git add -A`, because the parent index can only hold a gitlink. `git add` also writes line-ending and embedded-repository warnings to stderr with exit 0. A literal gate therefore raises in ordinary sparse checkouts, while an ad hoc exemption chosen during coding could hide a real enumeration failure.
- **Disposition Note**: On the sparse path the candidate-only nested scan fails on a traversal error. Outside the sparse path R9 keeps the current behavior. In a scratch repository, removal of an unreadable directory failed and kept the nested file, so the earlier text caused no loss there, but the capture must not claim completeness. AC9 has the failing case and a readable ignored counterpart.
- **Codified**: `I-3` | guard=`retry/test_sparse_checkout.py::test_nested_scan_error_retains_candidate`

### D8 [SHOULD_FIX] — No required proof that ordinary in-cone deletions survive the new absence protection
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The settled rule protects only excluded paths and persisted S/s entries. Every required absence test checks that a path is preserved. An implementation that over-protects, for example by mismatching check-rules output and treating all tracked paths as excluded, would pass the AC4 matrix and silently drop the user's in-cone deletions. The AC8 representable control does not say that it uses an unstaged in-cone deletion, and a staged removal would not exercise the classifier.
- **Disposition Note**: Add a mutation check that marks every absent tracked path as protected. The in-cone deletion tests must fail under it, in the same way the design already requires a mutant for the opposite error.

### D9 [OPTIONAL] — write-tree in step 1 can persist cleared skip bits before step 2 reads them
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: Step 1 runs write-tree on the private index under the user's sparse configuration. Step 2 then requires the persisted flags to be read before a command can auto-clear them. With sparse checkout active, reading the index clears skip-worktree for any path that lstat finds, including an empty directory at a file path. If the cache tree is not valid, write-tree writes that modified index back. Excluded paths are recovered by check-rules, but an included path that relied only on a manual bit loses its protection.
- **Disposition Note**: write-tree in step 1 runs with core.sparseCheckout=false and index.sparse=false, before any flag can be cleared.

### D10 [OPTIONAL] — Parent obstruction is always refused, even when the obstruction is ignored and capture stays lossless
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The populated-directory row refuses only when the contents and the protected entry cannot coexist in one tree. The parent row refuses unconditionally. If the replacing file or symlink is ignored by Git, it is outside the capture contract, so preserving the protected descendants is complete. Refusing there blocks snapshots, planning and adoption for the whole main checkout without a loss to prevent.
- **Disposition Note**: An ignored obstruction keeps the protected entries. Git evaluates the ignore rules during add -A and the protected-entry check refuses a real collision, so no separate ignore query is needed.

### D11 [SHOULD_FIX] — A repeated deferred cleanup can overwrite the only ref to a rescued edit after a partial removal
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: Removal is not atomic, and the -post ref has one fixed name that is moved without a condition. The first deferred cleanup pins the rescued edit as -post and starts deleting. If the removal times out or is interrupted partway, the directory remains with some files gone. The next cleanup captures that damaged directory. A deleted excluded file whose entry has its skip bit is correctly read as unmaterialized, so its old indexed content is kept. Any deleted in-cone file makes the tree differ from the result, so the design pins the fresh capture as -post again. This moves the ref away from the complete capture, and the directory is then removed. I-5 is formally satisfied because the damaged capture is reachable, but no ref holds the user's edit any more. The design does not say what happens to an existing -post ref that holds other trees.
- **Disposition Note**: Confirmed in store.py:564 (unconditional update-ref on a fixed name) and store.py:604-608 (a timed-out removal keeps the candidate for a later cleanup). A -post ref now never moves to other trees. A later capture with other trees gets its own ref through the existing create_unique_ref and is linked in an additive field, so a second cleanup can finish and an edit made between two cleanups is also kept. Retaining the directory forever was rejected because it would block an ordinary retry after a failed removal. I-5 and AC1 cover it.

### D12 [SHOULD_FIX] **[RECURRING]** — Define the sparse boundary for the new cleanup history
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The revised disposition preserves the session fields and the last-parent reader. The repository also exercises direct second-parent access, which changes meaning on the second distinct cleanup capture even in a full checkout.
- **Rounds Seen**: 5, 6
- **Pattern**: PRD R9 preserves the results, fields and errors of full checkouts with no skip-worktree entries. The revised removal invariant and history rule apply to every published candidate, so an ordinary full checkout with two different cleanup captures acquires a new returned field and changes which capture the existing post-cleanup fields identify.
- **Disposition Note**: Confirmed: test_retry.py:964 reads the staged tree at ^2. The previous capture now hangs on the staged index commit, as the reviewer proposed, and the published commit keeps its parent positions. A scratch prototype on Git 2.54.0 returned the latest staged tree at ^2 and through index_tree_sha_of, and the earlier working and staged trees after gc, also without HEAD.
- **Codified**: `I-5` | guard=`retry/test_sparse_checkout.py::test_repeated_full_checkout_cleanup_keeps_fields_and_staged_parent`

## Implementation checks

- [ ] D1 [BLOCKER] {"entrypoint":"RetryStore.session_diffs followed by RetryStore.resolve_session with cleanup enabled","expected":"The diff and reachable result contain the replacement content, or the worktree survives with a capture error. A clean result containing only the old blob cannot authorize removal.","invariant":"I-3 and I-5 require a present protected file's edited content to reach the pin or prevent removal.","scenario":"Give a materialized excluded file a non-racy cached stat record, set skip-worktree and core.trustctime=false, then rewrite it in place with equal-length content and restore its original mtime before starting capture."}
- [ ] D1 [BLOCKER] {"entrypoint":"RetryStore.create_snapshot on a sparse main checkout, and RetryStore.session_diffs plus RetryStore.resolve_session(cleanup=True) on a sparse candidate","expected":"The capture raises, the snapshot is not created, and the candidate is retained with snapshotError. It never returns a tree that still contains the in-cone file as unchanged. The control succeeds and its tree holds the edited bytes.","invariant":"I-2 and I-3: only a path with a skip-worktree bit or excluded by the active rules keeps its entry when it is absent. If that cannot be decided, the capture fails.","scenario":"Make git sparse-checkout check-rules fail as on Git 2.39. Every unmaterialized entry has its skip-worktree bit. Replace one tracked in-cone file with an empty directory and leave the change unstaged. Run a control in which the same path is a regular edited file."}
- [ ] D2 [SHOULD_FIX] {"entrypoint":"RetryStore.resolve_session(..., adopt=True) invoking snapshots.adopt_worktree","expected":"adopt_worktree rolls back out/a.txt and raises AdoptPreMutationError, out/a.txt does not exist, the pre-existing empty directory out/ still exists on disk, and the real index and session outcome remain unchanged.","invariant":"I-8 and design.md:62 require mid-write adoption rollback to remove newly created target files while preserving any pre-existing empty parent directory when reporting an untouched checkout (AdoptPreMutationError).","scenario":"In a sparse main checkout with a pre-existing empty directory out/ (containing an unmaterialized excluded file out/a.txt), adopt a candidate that edits out/a.txt and edits a second file whose write fails mid-write (for example via a read-only target or permission failure) after out/a.txt has been created on disk."}
- [ ] D2 [SHOULD_FIX] {"entrypoint":"RetryStore.resolve_session with adopt=True for a completed sparse candidate.","expected":"An untouched result requires the parent and leaf to match their preimages and the real index to be unchanged. If a directory change remains, the session stays unresolved with its write-started pending record and original backup reachable.","invariant":"I-7 and I-8 require exact restoration before reporting an untouched checkout. If restoration cannot be established, the saved pending record and backup remain available.","scenario":"Adopt an excluded addition beneath a directory missing at apply start. Inject a write-phase failure after creating that parent and before creating the leaf. Include a comparison case with an existing empty parent."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"RetryStore.session_diffs and RetryStore.resolve_session(adopt=True), with create_snapshot for the missing-index case","expected":"Raw diff-tree output lists exactly the in-cone path as D and does not list the excluded path. Adoption removes the in-cone file from the sparse destination and does not raise AdoptPreMutationError.","invariant":"Under active sparse rules, only excluded paths and persisted S/s entries keep their indexed content when absent. An absent in-cone tracked path without such a bit is recorded as a deletion.","scenario":"In a sparse candidate, remove an in-cone tracked file from disk without staging while an excluded tracked file is unmaterialized. Repeat for cone, non-cone and sparse-index setups, and take a main snapshot with the index file missing."}
