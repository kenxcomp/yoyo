# PRD: Fix Retry Store Data Loss on Sparse-Checkout Edits During Cleanup

Target branch: `main`. Baseline: `d2934cbc3d3c01ffb4cce32a377182926073d352`. Workflow tier: full TDD. CR tier: high-risk. Implementation and publishing are authorized.

The text up to "Completion evidence" is copied verbatim from the user-confirmed launch command. It is the authority. Everything after it elaborates and must not contradict it. The locked product decisions must not be asked again.

## Goal

Fix a data-loss defect in the existing t3-retry snapshot/cleanup store (`plugins/t3-workflow/retry/snapshots.py` and `plugins/t3-workflow/retry/store.py`, shared by both the standalone retry panel and CLI) where local edits outside a sparse-checkout cone can be silently omitted from snapshots and permanently deleted during candidate worktree cleanup.

### Goal & User Scenario
In `plugins/t3-workflow/retry/snapshots.py` (`capture_tree_commit`, lines 325-365), the temporary index preserves `skip-worktree` (`S`) entries and runs `git add -A` without accounting for files present on disk outside the sparse-checkout cone. When a candidate worktree (or checkout) has modified/added files on disk outside its sparse-checkout cone, the snapshot silently omits those edits, and subsequent `cleanup_session_worktrees` / adoption cleanup removes the candidate worktree, permanently losing the user's only copy.

### Locked Decisions
1. Zero Silent Data Loss on Sparse-Checkout Edits:
   - Across all shared retry store entry points (snapshot capture, adoption, and candidate worktree cleanup in `retry/snapshots.py` and `retry/store.py`), detect and safely protect local modifications/additions present on disk outside the sparse-checkout cone (either capturing them losslessly into the snapshot or failing closed and refusing destructive worktree removal when safe preservation cannot be guaranteed — finalized cleanly in Stage 1 against Git sparse-checkout semantics and existing `adopt_worktree` / `cleanup_session_worktrees` contracts).
2. Preserve Normal Sparse-Checkout Semantics:
   - Never misclassify normal unmaterialized/absent `skip-worktree` entries outside the sparse-checkout cone as deletions in captured snapshots or diffs.
   - Preserve full backward compatibility for non-sparse repositories, existing `refs/t3-snapshots/` format, and existing `retry/test_retry.py` and `retry/test_panel.py` behavior.

### Non-Goals
- Do NOT modify `nativebridge/` (owned by parallel in-flight `yoyo-native-ui-bridge`).
- Do NOT redesign the retry web panel UI.
- Do NOT change unrelated `t3-workflow` subsystems (such as `policy/`, `communication/wip*`, or `t3-cr-loop`).

### Remaining Assumptions
- Note: parallel in-flight `yoyo-native-ui-bridge` also edits `retry/snapshots.py` and `retry/store.py` and is near PR publication; if `origin/main` moves before Stage 3, rebase cleanly preserving both features.
- Classify any new test files in the metrics isolation guard (PR #53).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Completion evidence (from the launch command)
- New Red-to-Green unit and integration tests proving that local edits/additions present on disk outside a sparse-checkout cone are never silently dropped during capture_tree_commit, adoption, or cleanup_session_worktrees (either preserved faithfully in the snapshot or safely blocking worktree deletion fail-closed)
- New Red-to-Green tests proving that absent/unmaterialized skip-worktree files outside the sparse-checkout cone are never recorded as deletions in snapshots or diffs
- Existing retry regression suites (plugins/t3-workflow/retry/test_retry.py, plugins/t3-workflow/retry/test_panel.py, isolation guard, and install-skills.sh --check) pass cleanly on FINAL_SHA
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=high-risk) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed on the baseline)

Paths are relative to `plugins/t3-workflow/`. The results come from scratch repositories on macOS with Git 2.54.0 (Apple Git-157), using the retry API itself. Verify each before relying on it. "Cone" also stands for the patterns of a non-cone sparse checkout.

1. **The reported loss reproduces end to end.** The main checkout is sparse. `git worktree add` gives the candidate the same sparse patterns. An edit to a tracked file outside the cone of the candidate does not appear in `session_diffs`. `resolve_session(..., cleanup=True)` then pins a result that holds the old content, reports the candidate as cleaned and deletes the directory. No copy of the edit remains.
2. **Cause.** `capture_tree_commit` (`retry/snapshots.py:325`) runs `git add -A` on a copy of the index. Git leaves out tracked paths outside the sparse patterns and exits with 0. `dirtyCount` can be 1 while the tree is unchanged.
3. **The behavior depends on the kind of path and on configuration:**

| State on disk | Baseline capture |
|---|---|
| Only absent paths outside the cone | Correct: no change recorded |
| Tracked file outside the cone edited | Silent loss, `dirtyCount` 1 |
| Same, with `sparse.expectFilesOutsideOfPatterns=true` | Silent loss, `dirtyCount` 0 |
| `git update-index --skip-worktree` set by hand, no sparse checkout, file edited | Silent loss, `dirtyCount` 0 |
| Untracked file outside the cone | `git add` exits with 1, so the capture raises. The candidate is retained. Snapshot, session planning and adoption fail for the whole checkout |
| Sparse checkout whose index file is missing | Correct tree today, because `git add -A` skips the paths outside the cone |

4. Current Git clears the skip-worktree bit in memory for a path that is present, unless `sparse.expectFilesOutsideOfPatterns` is true or `core.sparseCheckout` is off. `git ls-files -v` prints `S` for skip-worktree and `s` for skip-worktree plus assume-unchanged. The existing code clears only `h`.
5. **A prototype captured these cases without loss.** In the temporary index only: clear skip-worktree for listed paths that are present on disk, then run `git add -A` with `-c core.sparseCheckout=false`. Absent paths kept their bit and were not recorded as deletions. This also worked with a sparse index. Two traps remain: with that option and an index built by a plain `read-tree`, which carries no skip-worktree bits, every absent path would become a deletion; and an empty directory at the path of a tracked file counts as present and was recorded as a deletion. `git add --sparse` alone did not capture an edit under a skip-worktree bit that Git does not clear by itself. The prototype is evidence, not a decision.
6. **Adoption into a sparse checkout** (`adopt_worktree`, `retry/snapshots.py:786`):
   - An edit or addition outside the cone that is in the pinned result is written to disk in the main checkout. The real index stays as it is. This works today.
   - A deletion outside the cone reports `applied` with `changedCount` 1. The skip-worktree entry stays in the real index and the file is absent, so Git and later captures read the path as unmaterialized. The deletion is lost while the session is marked adopted. Adoption must not touch the real index, so this cannot be expressed there.
   - When the main checkout holds a hidden edit of the same file, adoption stops with "changed externally" in the default configuration. With `sparse.expectFilesOutsideOfPatterns=true` the candidate edit was dropped at capture, adoption reported success with `empty: true`, and the candidate was deleted.
   - `pending_adoption_state` and the pre-adopt backup use the same capture, so they are blind to the same paths.
7. `capture_tree_commit` has these callers: `create_snapshot`, `candidate_diff_bytes`, `_isolated_worktree_three_way_delta`, `pending_adoption_state` and `RetryStore._snapshot_candidate_worktree`. `remove_worktree` is called from `create_candidate_worktree`, the rollback of `plan_session` and `_cleanup_candidates`. The CLI (`scripts/t3-retry.py`) and the panel (`retry/panel.py`) reach the store only through these.
8. **Parallel work.** The in-flight branch `feat/yoyo-native-ui-bridge` moves the index copy and the clearing of assume-unchanged out of `capture_tree_commit` into a helper `private_index(top, head_sha, directory, *, config=())`. A preview reads through the same helper to show what the capture records. It also adds `lock_held` to the adoption functions and `prune` to `remove_worktree`. The design must stay easy to carry into that shape.

## Requirements

- **R1 Lossless or refused.** For each candidate worktree the store removes, every local modification or addition that is on disk outside the cone is in the pinned result (or its `-post` ref) or the worktree is retained with a reason in `snapshotError`. The same holds for tracked paths with a manually set skip-worktree bit.
- **R2 Absent is not deleted.** A skip-worktree path that is not on disk keeps its indexed content in the snapshot tree. It never appears as a deletion in a snapshot, `candidate_diff`, `session_diffs`, an adoption patch or the backup. This includes a missing index file.
- **R3 Explicit changes stay.** A staged removal, edit or addition outside the cone is recorded as today.
- **R4 Snapshots and planning work.** An untracked file outside the cone does not make a snapshot, session planning or an adoption of unrelated paths fail, unless the design shows that a lossless capture is impossible in that case.
- **R5 Honest adoption.** The pre-adopt backup holds the hidden edits of the main checkout. Adoption never overwrites them silently. Adoption never reports success for a change that the checkout cannot represent without a change to the real index. In that case it fails before the first write, and the candidate result stays pinned.
- **R6 Consistent reporting.** The dirty count, the captured tree and the diff agree about paths outside the cone.
- **R7 Fail closed.** If Git or the file system cannot tell whether a path is present, or an older Git lacks a needed option, the capture raises. It never returns an incomplete snapshot.
- **R8 No side effects.** The real index, the sparse patterns, the Git configuration and files on disk stay unchanged by a capture.
- **R9 Unchanged elsewhere.** Repositories without skip-worktree entries and without sparse checkout yield the same trees, fields and errors as before. The format under `refs/t3-snapshots/` and the stored session JSON stay readable in both directions.
- **R10 Raw paths and links.** Paths are handled as bytes. A path reached through a symbolic link in a parent directory does not count as present. Submodule and nested Git protection keeps working for paths outside the cone.

## Constraints

- Follow the existing contracts: `AdoptPreMutationError` means that the checkout and index are untouched, `NestedGitRetainedError` retains a worktree, and `snapshotError` explains a retained candidate.
- Files that Git ignores are not captured inside the cone today. Paths outside the cone follow the same rule. This task does not change it.
- Edits made between the capture and the removal are an existing limit inside and outside the cone. This task does not widen it.
- Standard library only. Production changes stay in `retry/snapshots.py` and `retry/store.py`. New tests go into a new file in `retry/`, because `test_retry.py` has 2099 lines and the parallel branch may touch it.
- Keep the change small. `snapshots.py` has 963 lines and `store.py` has 982. A split of these files is not part of this task.
- `skills/t3-retry/SKILL.md` describes the boundary of the captures. Update it when the user-visible behavior changes.

## Acceptance criteria

Each criterion is checked in a cone checkout unless it names another setup.

- **AC1** A tracked file outside the cone is edited in a candidate. The edit is in `session_diffs`, in the pinned result after `resolve_session`, and in the result or `-post` ref after `cleanup_session_worktrees`.
- **AC2** An untracked, not ignored file outside the cone is added in a candidate. Same outcome as AC1, or the worktree is retained with a reason.
- **AC3** AC1 holds with `sparse.expectFilesOutsideOfPatterns=true`, with a skip-worktree bit set by hand without sparse checkout, with skip-worktree plus assume-unchanged, with a non-cone checkout and with a sparse index.
- **AC4** Absent paths outside the cone appear as no change in snapshots, diffs and backups. This includes a candidate with other edits, a sparse index and a missing index file.
- **AC5** A snapshot of a sparse main checkout with an edited and an untracked file outside the cone succeeds and holds both. The real index bytes, `git ls-files -v`, `git status` and the sparse patterns are unchanged.
- **AC6** Adoption of an unrelated change keeps hidden edits of the main checkout byte for byte, and the pre-adopt backup holds them. A conflicting change to the same file is refused or merged by the existing three-way rules, never overwritten.
- **AC7** Adoption of an edit or addition outside the cone writes the file. An interrupted adoption of such a change is classified by `pending_adoption_state` as it is for a path inside the cone.
- **AC8** Adoption of a deletion that the main checkout cannot represent fails before the first write, leaves the session unresolved and keeps the result.
- **AC9** If the presence check or the capture fails, no worktree is removed and the reason is recorded.
- **AC10** `retry/test_retry.py` and `retry/test_panel.py` pass unchanged. The isolation guard lists the new test file. `install-skills.sh --check` passes.

## Open technical questions for the design

1. Capture the paths, refuse, or combine both? Name the exact Git operations and the minimum Git version they need.
2. How is presence decided for a directory at the path of a tracked file, a parent replaced by a file or link, and a submodule path?
3. How does the missing index file keep R2?
4. Where does the check for AC8 belong, and what exactly makes a deletion unrepresentable?
5. Does `remove_worktree` need its own guard, or is the capture in front of it enough for each caller?
6. What does the presence check cost in a repository with several hundred thousand skip-worktree entries?

There is no open product question.
