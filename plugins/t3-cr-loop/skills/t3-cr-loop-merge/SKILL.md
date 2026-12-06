---
name: t3-cr-loop-merge
description: Run the T3 Code multi-model review convergence loop, then merge the reviewed feature branch into the local default branch without pushing (worktree-aware).
---

# T3 CR Loop Merge (Local Merge — Never Push)

Resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path and read `<PLUGIN_ROOT>/references/review-protocol.md` (authoritative Steps 0, 2–7, shared Step 8 Final Full Verification Gate, and Step 9). **NEVER** substitute `create_threads` or `t3_thread_launch` for `delegate_task`, and NEVER pass `runtimeMode: "approval-required"` (omit `runtimeMode`); under ACP fallback (`T3_ACP_MCP_NODE`), dispatch `delegate_task` via `scripts/t3-delegate-dispatch.sh` and other tools via `acp-mcp-call`, else STOP. Never push to any remote; keep current worktree.

## Extra Knobs
- `CR_MERGE_TARGET=` — local target branch (unset → auto-detected local default branch).
- `CR_MERGE_FF=auto` — `auto` (default), `ff-only`, or `no-ff`.

## Procedure

1. **Step 0 — Capabilities & Configuration**: run protocol Step 0.
2. **Step 1 — Preflight (local-only, zero network)**:
   - Auto-detect `CR_MERGE_TARGET` locally (`refs/remotes/origin/HEAD` if matching `refs/heads/` exists, else `main` → `master`); set `BASE="${EXPLICIT_BASE:-$CR_MERGE_TARGET}"`.
   - Check `bash "$T3_STATE" tree-clean` (`TREE=clean`), record `START=$(git rev-parse HEAD)` and `FEATURE_BRANCH=$(git branch --show-current)` (abort on detached HEAD or `FEATURE_BRANCH == $CR_MERGE_TARGET`).
   - Verify `refs/heads/$CR_MERGE_TARGET` and `BASE` resolve and `git merge-base --is-ancestor "$BASE" "$CR_MERGE_TARGET"`.
   - **Base-currency gate** (`CR_LOOP_REQUIRE_REBASED=1`): require `git merge-base --is-ancestor "$BASE" HEAD`; if stale, ask user **(A) Rebase first** (`git rebase "$BASE"`) or **(B) Abort**. Never auto-rebase.
3. **Steps 2–7 — Review Loop**: run protocol Steps 2–7 with local `BASE`.
4. **Step 8 — Final Full Verification Gate & Local Merge into `$CR_MERGE_TARGET`** (after convergence):
   - **8.0 Final Full Verification Gate**: run protocol **Step 8 Final Full Verification Gate** (`verify-final-gate` + full task-scope verification) BEFORE checking merge preconditions (on code fix return to Step 3; on non-code failure defer `final-verification-failed`).
   - **Merge preconditions** (defer on failure):
     - **(a)** `verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD"` passed (`FINAL_GATE_OK=1`), `[ "$(git branch --show-current)" = "$FEATURE_BRANCH" ]`, `[ "$FEATURE_BRANCH" != "$CR_MERGE_TARGET" ]`.
     - **(b)** Coverage: pin `EXPECTED_TARGET_SHA=$(git rev-parse --verify "refs/heads/$CR_MERGE_TARGET")`, `MERGE_BASE=$(git merge-base "$EXPECTED_TARGET_SHA" "$LAST_REVIEWED_HEAD")`, require `git merge-base --is-ancestor "$REVIEWED_BASE_SHA" "$MERGE_BASE"` (immutable `REVIEWED_BASE_SHA` from `mark-converged` / `release-state get`).
     - **(c)** `CR_MERGE_FF`: pass if `$LAST_REVIEWED_HEAD` is already ancestor of `$EXPECTED_TARGET_SHA`; else defer if `$MERGE_BASE != $EXPECTED_TARGET_SHA` and `CR_MERGE_FF=ff-only`.
   - **Worktree-aware serialized attached merge** (never `--force`, `-X theirs`/`-X ours`, `--no-verify`, or `git push`; hold exclusive lock `"$(git rev-parse --path-format=absolute --git-common-dir)/cr-loop-merge.lock"` across detection, merge, and 3-case post-merge check):
     - Detect target worktree: `MAIN_WT=$(git worktree list --porcelain | awk -v t="refs/heads/$CR_MERGE_TARGET" '/^worktree / {wt=$0; sub(/^worktree /, "", wt)} $0=="branch "t {print wt; exit}')`. Map `CR_MERGE_FF`: `auto` → empty, `ff-only` → `--ff-only`, `no-ff` → `--no-ff`.
     - **3-case post-merge check** (`NEW_TARGET_SHA=$(git rev-parse HEAD)` on merged worktree): accept ONLY (1) already up to date (`NEW == EXPECTED` and `LAST_REVIEWED_HEAD` ancestor of `NEW`), (2) fast-forward (`NEW == LAST_REVIEWED_HEAD` and `EXPECTED` ancestor of `NEW`), or (3) merge commit (`HEAD^1 == EXPECTED` and `HEAD^2 == LAST_REVIEWED_HEAD`); else defer and instruct re-running `/t3-cr-loop-merge`.
     - **Path A (not checked out elsewhere)**: under lock, `git checkout "$CR_MERGE_TARGET"`, verify `HEAD == EXPECTED_TARGET_SHA` and `tree-clean == TREE=clean`, run `git merge $MERGE_FLAG "$LAST_REVIEWED_HEAD"`, verify 3-case check, then `git checkout "$FEATURE_BRANCH"` (on failure: `git merge --abort 2>/dev/null || true; git checkout "$FEATURE_BRANCH"` and defer).
     - **Path B (checked out in `$MAIN_WT`)**: never `--detach` `$MAIN_WT`; under lock, verify branch `== $CR_MERGE_TARGET`, `HEAD == EXPECTED_TARGET_SHA`, and `tree-clean == TREE=clean` (else defer `merge-target-locked`), run `git -C "$MAIN_WT" merge $MERGE_FLAG "$LAST_REVIEWED_HEAD"`, verify 3-case check (on conflict: `git -C "$MAIN_WT" merge --abort` and defer `merge-conflict`).
   - Delete only untracked repo-root `.cr-loop-handoff-round-*.md` after merge succeeds; preserve worktree and ledger.
5. **Step 9 — Report / Handoff**: protocol Step 9 lines plus `Merge status`, `Worktree status: preserved at <pwd>`, and `Remote status: untouched`.
