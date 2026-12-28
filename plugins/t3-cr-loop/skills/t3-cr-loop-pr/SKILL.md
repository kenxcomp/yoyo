---
name: t3-cr-loop-pr
description: Run the T3 Code multi-model review convergence loop, auto-rebase onto the latest PR base with confirmation if it moved, push the feature branch, and create or update the PR using T3 Code native pull_request_* tools (gh fallback).
---

# T3 CR Loop PR (Auto-Rebase, Push & Open/Update PR)

Resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path and read `<PLUGIN_ROOT>/references/review-protocol.md` (authoritative Steps 0, 2–7, shared Step 8 Final Full Verification Gate, and Step 9). **NEVER** substitute `create_threads` or `t3_thread_launch` for `delegate_task`, and NEVER pass `runtimeMode: "approval-required"` (omit `runtimeMode`); under ACP fallback (`T3_ACP_MCP_NODE`), dispatch `delegate_task` via `scripts/t3-delegate-dispatch.sh` and other tools via `acp-mcp-call`, else STOP.

> **On-demand cold-path reference**: read `<PLUGIN_ROOT>/references/pr-fallback-and-recovery.md` **ONLY** when Step 8.0 needs rebasing / post-rebase confirmation, when force-updating an existing PR (`REBASED_IN_8_0=1`), or when using the `gh` CLI fallback.

## Extra Knobs
- `CR_PR_REMOTE=origin` · `CR_PR_BASE=` (auto-detected remote default) · `CR_PR_AUTO_REBASE=1` (`0` defers when target moved) · `CR_PR_DRAFT=0` · `CR_PR_TITLE=` (≤70 chars).

## Procedure

1. **Step 0 — Capabilities & Configuration**: run protocol Step 0.
2. **Step 1 — Preflight**:
   - Resolve `REMOTE="${CR_PR_REMOTE:-origin}"`, `CR_PR_BASE` (`refs/remotes/$REMOTE/HEAD`, fallback `main` → `master`), `PR_TARGET_REF="refs/remotes/$REMOTE/$CR_PR_BASE"`, `BASE="${EXPLICIT_BASE:-$REMOTE/$CR_PR_BASE}"`.
   - **Post-rebase resume recovery**: read `bash "$T3_STATE" release-state get`; if `REBASED_IN_8_0=1`, `TARGET_BASE_SHA` is non-empty, `CONVERGED_HEAD == $(git rev-parse HEAD)`, `CONVERGED_BASE_SHA == TARGET_BASE_SHA`, and `git merge-base --is-ancestor "$TARGET_BASE_SHA" HEAD`, adopt `BASE="$TARGET_BASE_SHA"` so `next` hits `PURPOSE=converged` (`CONVERGENCE_RECORDED=1`, `POST_REBASE_CONFIRMED=1`) and jumps straight to Step 8.
   - **PR tooling check**: prefer T3 native `pull_request_*` (including Step 0 ACP fallback when not declared natively) whenever `git remote get-url "$REMOTE"` matches this thread's bound repo; only if target repo differs OR both native and ACP tools are unavailable, verify `gh auth status` and use `pr-fallback-and-recovery.md` Section C.
   - Fetch `git fetch "$REMOTE" "$CR_PR_BASE" --quiet`; verify `tree-clean == TREE=clean`; record `START=$(git rev-parse HEAD)` & `FEATURE_BRANCH=$(git branch --show-current)` (abort on detached HEAD or `FEATURE_BRANCH == $CR_PR_BASE`); verify `BASE` and `$PR_TARGET_REF` resolve.
   - **Base-currency gate** (`CR_LOOP_REQUIRE_REBASED=1`, before coverage check): require BOTH `$BASE` and `$PR_TARGET_REF` to be ancestors of `HEAD` (if stale, request decision — orchestrated: escalate via `decision.required` in English; standalone: ask user directly — between **(A) Rebase first** or **(B) Abort**; never auto-rebase at preflight).
   - **PR diff coverage check**: compute `PR_MB=$(git merge-base "$PR_TARGET_REF" HEAD)` and `BASE_MB=$(git merge-base "$BASE" HEAD)`; require `git merge-base --is-ancestor "$BASE_MB" "$PR_MB"`.
3. **Steps 2–7 — Review Loop**: run protocol Steps 2–7 with `BASE`, refreshing reviewer selection at Step 3b before each new round (including 8.0 post-rebase); capture immutable `REVIEWED_BASE_SHA` from `mark-converged` / `release-state get`.
4. **Step 8 — Target Freshness, Final Full Verification Gate, Push & PR**:
   - **8.0 Target freshness (`CR_PR_AUTO_REBASE != 0`)**: re-fetch `git fetch "$REMOTE" "$CR_PR_BASE" --quiet` → `NEW_BASE_TIP=$(git rev-parse "$PR_TARGET_REF")`, `PR_MB=$(git merge-base "$NEW_BASE_TIP" "$LAST_REVIEWED_HEAD")`. If `NEW_BASE_TIP` is ancestor of `LAST_REVIEWED_HEAD` AND `REVIEWED_BASE_SHA` is ancestor of `PR_MB`, proceed to **8.1**. Otherwise read `<PLUGIN_ROOT>/references/pr-fallback-and-recovery.md` Section A (rebase + release-intent + deterministic non-rule doc fast-pass via `post-rebase-check` & `mark-converged --post-rebase-fast-pass`, falling back fail-closed to 1 `post-rebase-confirmation` round whenever any rule/config/code/overlap/patch-drift invariant fails; Step 8.1 `verify-final-gate` is always required).
   - **8.1 Final Full Verification Gate (ALL `CR_PR_AUTO_REBASE` values — runs ONCE on final candidate `LAST_REVIEWED_HEAD`)**:
     - Run protocol **Step 8 Final Full Verification Gate** (`verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD"` + full task-scope verification).
     - On code fix: commit, preserve persisted `rel_pinned_remote_head_sha` / `rel_rebased_in_8_0`, return to Step 3 (`BASE`).
     - On non-code failure: preserve release-state lease, do NOT push, defer `final-verification-failed`.
   - **8.2 Preconditions (re-verified right before push)**:
     - `verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD"` passes (`FINAL_GATE_OK=1`), branch `== $FEATURE_BRANCH != $CR_PR_BASE`, unless `REBASED_IN_8_0=1` upstream is ancestor of/contains `$REVIEWED_BASE_SHA`, and re-fetched `PR_TARGET_TIP` satisfies both `is-ancestor "$PR_TARGET_TIP" "$LAST_REVIEWED_HEAD"` and `is-ancestor "$REVIEWED_BASE_SHA" "$PR_MB"` (defer on failure). Confirm target repo matches T3 PR tools.
   - **8.3 Push (exact reviewed SHA refspec; never `--no-verify`, bare `--force`, or `$CR_PR_BASE`)**:
     - Task with the visual gate of T3 Workflow (its card names it, or `verify-final-gate` reports `visual gate`): replace each push below by `t3-visual-gate.py push`: `python3 -B "<t3-workflow plugin root>/scripts/t3-visual-gate.py" push --remote "$REMOTE" --commit "$LAST_REVIEWED_HEAD" --branch "$FEATURE_BRANCH"`. After a CR fix run `verify-final-gate` first. If it reports a stale gate, capture and judge again (`references/visual-gate.md` of T3 Workflow).
     - Upstream unset: `git push "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"` + `git branch --set-upstream-to="$REMOTE/$FEATURE_BRANCH" "$FEATURE_BRANCH"`.
     - Upstream set & `REBASED_IN_8_0=0`: `git push "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"`.
     - Upstream set & `REBASED_IN_8_0=1`: read `<PLUGIN_ROOT>/references/pr-fallback-and-recovery.md` Section B (user-confirmed `--force-with-lease`).
     - Run `bash "$T3_STATE" release-state clear` once push succeeds.
   - **8.4 Open / Update PR & Read-Back Verify**:
     - **T3 native / ACP `pull_request_*` path** (for `gh` fallback, read `pr-fallback-and-recovery.md` Section C):
       1. `pull_request_list(state: "open")` for `$FEATURE_BRANCH` → `$CR_PR_BASE`. If none, call `pull_request_create(base: "$CR_PR_BASE", title: "$PR_TITLE", body: "$PR_BODY", draft: <CR_PR_DRAFT==1>)`.
       2. Whenever an existing PR is used (from `pull_request_list` OR returned by `pull_request_create` race): call `link_pull_request` if needed, FIRST read via `pull_request_read(repository: "<owner/repo>", number: <PR_NUMBER>, include: ["body"])` and **verify `baseBranch == "$CR_PR_BASE"`, `headBranch == "$FEATURE_BRANCH"`, `headSha == "$LAST_REVIEWED_HEAD"` BEFORE modifying** (abort & surface mismatch); then upsert two-tier `## Test plan` (bound to `LAST_REVIEWED_HEAD`), treat `## Accepted Risks` and legacy `## 已知风险 (Accepted Risks)` as the same section (replacing any legacy heading with `## Accepted Risks` when 4r risks exist, or removing stale risk disclosures if none remain), and treat `## Business Impact` and legacy `## 业务影响` as the same section (replacing any legacy heading with `## Business Impact`), preserving unrelated sections, and call `pull_request_update`.
       3. **Post-create/update read-back**: call `pull_request_read(include: ["body"])` and verify `baseBranch`, `headBranch`, `headSha == "$LAST_REVIEWED_HEAD"`, two-tier `## Test plan` matching `LAST_REVIEWED_HEAD`, no duplicate/stale legacy `## 已知风险 (Accepted Risks)` or `## 业务影响` headings, and every accepted `Cn` (trigger + business impact) when 4r risks exist.
     - **PR body sections (English by default)**: `## Summary`, `## Test plan` (two-tier: intermediate focused vs final converged full verification on `LAST_REVIEWED_HEAD`), `## Multi-Model Review`, `## Accepted Risks` (when 4r used), `## Business Impact` (exact English summary from Step 9).
     - Delete `.cr-loop-handoff-round-*.md` after push + PR read-back succeed; preserve worktree and ledger.
5. **Step 9 — Report / Handoff**: protocol Step 9 lines plus `Rebase status`, `Push status`, `PR status` (verified URL), `Worktree status: preserved at <pwd>`.
