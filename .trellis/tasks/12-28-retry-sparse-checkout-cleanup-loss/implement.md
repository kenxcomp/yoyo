# Implementation plan

Governed by `prd.md` and `design.md`. Production changes stay in `plugins/t3-workflow/retry/snapshots.py` and `plugins/t3-workflow/retry/store.py`. Work in this order, because adoption and removal rely on the capture.

## Ownership

- **Red** owns `plugins/t3-workflow/retry/test_sparse_checkout.py`: business tests through `RetryStore` with real temporary repositories and linked worktrees, checked with `git show`, `ls-tree` and raw `diff-tree`.
- **Blue** owns the two production files, `plugins/t3-workflow/retry/test_sparse_unit.py` (class table, record parsing, ref selection), the isolation guard entries and `skills/t3-retry/SKILL.md`.
- Neither side changes assertions in `test_retry.py` or `test_panel.py`.

## Steps

### 1. Baseline
- [ ] Record HEAD, `git --version` and the result of `python3 -B -m unittest discover -s plugins/t3-workflow/retry`. The planning baseline was 25 tests passing in 176 s.
- [ ] Red writes the tests and records which fail on the baseline. Absent-path tests pass there and are listed separately as regression guards.

### 2. Capture (`snapshots.py`)
- [ ] Detect the sparse path. Without it, keep the present commands, fields and errors.
- [ ] Add one classification function with the classes content, gitlink, missing and obstructed. All later decisions read only this class.
- [ ] Select excluded entries by bit and `check-rules -z`. After a `check-rules` failure, continue only if every entry without a bit is content or gitlink, and only widen the re-read.
- [ ] Prepare flags in the private index, collect, and verify with the four checks of design step 7. Pass a traversal error handler to the nested repository scan on the sparse path only.
- [ ] Derive `dirtyCount` on the sparse path from HEAD and the captured tree.
- [ ] Gate: AC1 to AC5 for diffs and snapshots, and the unchanged retry suite.

### 3. Adoption (`snapshots.py`)
- [ ] Add the deletion preflight before the write-start callback.
- [ ] Remove disk-absent targets from the apply base before the callback, also on the two-phase path for case collisions.
- [ ] Record the existing parents with `pre_disk`. Compare and restore parents as well as leaves.
- [ ] Gate: AC6 to AC8, and pending classification in `test_retry.py`.

### 4. Candidate removal (`store.py`, `snapshots.py`)
- [ ] Deduplicate against the trees of the live result ref. Check `resultSha` and `repoRoot`.
- [ ] Start every candidate snapshot step with the link recovery from the `-post` ref. Deferred cleanup never moves an existing `-post` ref and retains a directory that differs from it. A repeated resume chains a later capture with other trees through the staged index commit and moves the ref with a compare-and-swap.
- [ ] Save the session after each capture and before each removal in deferred cleanup. Write `snapshotError` also after a failed removal.
- [ ] Use one helper for both unpublished rollbacks. Add the general retention error with `NestedGitRetainedError` as a subclass.
- [ ] Gate: AC1, AC2 and AC9 through `resolve_session` and `cleanup_session_worktrees`.

### 5. Delivery
- [ ] Register both new test files in the `HELPER` map of `plugins/t3-workflow/tests/test_observation_isolation.py`. `isolate_home(self)` is the first fixture action.
- [ ] Update `plugins/t3-workflow/skills/t3-retry/SKILL.md` as the design lists.
- [ ] Prove the regression guards with the two temporary mutations of the design. Remove both mutations.
- [ ] Measure entries, subprocesses and time on a large sparse fixture and report them. Do not assert on time.
- [ ] Before Stage 3, fetch `origin/main`. If the native bridge work has landed, move seeding and flag preparation into its `private_index` helper, keep its lock and prune behavior, do not edit `nativebridge/`, and rerun the affected tests.

## Acceptance mapping

| PRD criterion | Red business tests | Blue unit tests |
|---|---|---|
| AC1 | Edited excluded file in diff, result ref and `-post` ref, interruption, partial removal, stale stat data | ref selection |
| AC2 | Excluded addition in diff, snapshot, planning and cleanup, ignored addition left out | sparse path detection |
| AC3 | Matrix of bits, patterns and index formats | record parsing, class table |
| AC4 | Absent entries kept next to in-cone deletions, staged edits, intent-to-add | class table |
| AC5 | Main checkout capture, checkout state identical before and after | `dirtyCount` |
| AC6 | Unrelated and overlapping adoption, retry after an interruption | none |
| AC7 | Adoption writes, pending classification, failed check, failed write | parent record |
| AC8 | Refused and representable deletions | preflight selection |
| AC9 | Every refusal with its harmless counterpart, both rollbacks, healthy siblings | step 4 and step 7 outcomes |
| AC10 | Existing suites, guard, installer and acceptance runner | none |

## Codified invariants

- **I-3**: `retry/test_sparse_checkout.py::test_stale_stat_edit_is_captured_with_set_and_cleared_bit`
- **I-5**: `retry/test_sparse_checkout.py::test_unsaved_second_cleanup_capture_is_linked_on_retry`
- **I-5**: `retry/test_sparse_checkout.py::test_repeated_full_checkout_cleanup_keeps_fields_and_staged_parent`
- **I-5**: `retry/test_sparse_checkout.py::test_repeated_resume_chains_the_earlier_capture`
- **I-8**: `retry/test_sparse_checkout.py::test_apply_check_failure_leaves_absent_target_and_parents_untouched`
- **I-3**: `retry/test_sparse_checkout.py::test_nested_scan_error_retains_candidate`

## Reviewed implementation checks

These rows are copied verbatim from the review ledger.

- [ ] D1 [BLOCKER] {"entrypoint":"RetryStore.session_diffs followed by RetryStore.resolve_session with cleanup enabled","expected":"The diff and reachable result contain the replacement content, or the worktree survives with a capture error. A clean result containing only the old blob cannot authorize removal.","invariant":"I-3 and I-5 require a present protected file's edited content to reach the pin or prevent removal.","scenario":"Give a materialized excluded file a non-racy cached stat record, set skip-worktree and core.trustctime=false, then rewrite it in place with equal-length content and restore its original mtime before starting capture."}
- [ ] D1 [BLOCKER] {"entrypoint":"RetryStore.create_snapshot on a sparse main checkout, and RetryStore.session_diffs plus RetryStore.resolve_session(cleanup=True) on a sparse candidate","expected":"The capture raises, the snapshot is not created, and the candidate is retained with snapshotError. It never returns a tree that still contains the in-cone file as unchanged. The control succeeds and its tree holds the edited bytes.","invariant":"I-2 and I-3: only a path with a skip-worktree bit or excluded by the active rules keeps its entry when it is absent. If that cannot be decided, the capture fails.","scenario":"Make git sparse-checkout check-rules fail as on Git 2.39. Every unmaterialized entry has its skip-worktree bit. Replace one tracked in-cone file with an empty directory and leave the change unstaged. Run a control in which the same path is a regular edited file."}
- [ ] D2 [SHOULD_FIX] {"entrypoint":"RetryStore.resolve_session(..., adopt=True) invoking snapshots.adopt_worktree","expected":"adopt_worktree rolls back out/a.txt and raises AdoptPreMutationError, out/a.txt does not exist, the pre-existing empty directory out/ still exists on disk, and the real index and session outcome remain unchanged.","invariant":"I-8 and design.md:62 require mid-write adoption rollback to remove newly created target files while preserving any pre-existing empty parent directory when reporting an untouched checkout (AdoptPreMutationError).","scenario":"In a sparse main checkout with a pre-existing empty directory out/ (containing an unmaterialized excluded file out/a.txt), adopt a candidate that edits out/a.txt and edits a second file whose write fails mid-write (for example via a read-only target or permission failure) after out/a.txt has been created on disk."}
- [ ] D2 [SHOULD_FIX] {"entrypoint":"RetryStore.resolve_session with adopt=True for a completed sparse candidate.","expected":"An untouched result requires the parent and leaf to match their preimages and the real index to be unchanged. If a directory change remains, the session stays unresolved with its write-started pending record and original backup reachable.","invariant":"I-7 and I-8 require exact restoration before reporting an untouched checkout. If restoration cannot be established, the saved pending record and backup remain available.","scenario":"Adopt an excluded addition beneath a directory missing at apply start. Inject a write-phase failure after creating that parent and before creating the leaf. Include a comparison case with an existing empty parent."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"RetryStore.session_diffs and RetryStore.resolve_session(adopt=True), with create_snapshot for the missing-index case","expected":"Raw diff-tree output lists exactly the in-cone path as D and does not list the excluded path. Adoption removes the in-cone file from the sparse destination and does not raise AdoptPreMutationError.","invariant":"Under active sparse rules, only excluded paths and persisted S/s entries keep their indexed content when absent. An absent in-cone tracked path without such a bit is recorded as a deletion.","scenario":"In a sparse candidate, remove an in-cone tracked file from disk without staging while an excluded tracked file is unmaterialized. Repeat for cone, non-cone and sparse-index setups, and take a main snapshot with the index file missing."}

## Obligations from the closed review

Amended after the rebase onto 07fe587 (see the amendment in `design.md`). The rows below state the amended outcome. The user closed the review after round 6. No independent reviewer has seen the last revision of the candidate removal rules (design classes D5 and D12), so these tests are mandatory in Stage 2, and Stage 3 checks the rule explicitly. All use `RetryStore.resolve_session` and `RetryStore.cleanup_session_worktrees`.

- [ ] Partial removal (D11): the first removal deletes the edited excluded file and an in-cone file and raises `TimeoutExpired`. A second cleanup retains the directory with a reason, and the linked `-post` ref has not moved and holds the rescued bytes. After the user deletes the directory, cleanup finishes.
- [ ] Failed save (D5): the session save fails after the `-post` capture of a cleanup. A retry links the ref. It removes an unchanged directory and retains one that returned to the result trees.
- [ ] Repeated resume (D5, D12): an adoption that was interrupted before its first write is resumed twice, each time after another edit of the candidate. The ref holds the latest capture, `<ref>^2` its staged tree and `<ref>^2^2` the earlier capture.
- [ ] Cleared pending record (D5): a resume pins a `-post` capture, the adoption is refused before its first write, the candidate changes again, and an ordinary resolution with cleanup follows. The saved session links the rescued bytes.
- [ ] Abandoned adoption (D5): cancel with `confirm_pending="abandon"` while a `-post` ref exists that the session does not name. The saved session links it.
- [ ] Full checkout (D12): working and staged bytes change after a failed removal. The directory is retained, the fields and the ref stay, and `<ref>^2` and `index_tree_sha_of` return the staged tree of the capture.

## Affected legacy behavior

Non-sparse capture, dirty submodule reporting, nested repository retention, staged-only edits, `resultRef` identity, pending adoption recovery, batch rollback and per-candidate isolation. `test_retry.py` and `test_panel.py` cover them.

## Verification

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/retry
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p test_observation_isolation.py
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge_*.py'
bash plugins/t3-workflow/scripts/install-skills.sh --target "$TMP_TARGET"
bash plugins/t3-workflow/scripts/install-skills.sh --target "$TMP_TARGET" --check
bash plugins/t3-workflow/scripts/install-skills.sh --target "$TMP_TARGET" --uninstall
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py test_retry test_panel test_sparse_checkout test_sparse_unit
```

Other suites are not affected. Run them only if the diff reaches their code.

## Rollback

Revert the code commits. Stored data needs no conversion. Follow the rollback note in `design.md`.
