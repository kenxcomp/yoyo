---
name: t3-cr-loop-pr
description: Run the T3 Code multi-model review convergence loop, auto-rebase onto the latest PR base with confirmation if it moved, push the feature branch, and create or update the PR using T3 Code native pull_request_* tools (gh fallback).
---

# T3 CR Loop PR (Auto-Rebase, Push & Open/Update PR)

Run the shared T3 Code multi-model review protocol from `<PLUGIN_ROOT>/references/review-protocol.md` (resolved via `../../` from this `SKILL.md`'s real path). After convergence, ensure the branch sits cleanly on top of the latest PR target, push the feature branch, and open or update the PR using T3 Code's native `pull_request_*` tools (falling back to `gh` CLI only when native PR tools are absent or when `CR_PR_REMOTE` targets a different repository than the thread's bound repository).

## Extra Knobs
- `CR_PR_REMOTE=origin` — remote for push and PR target.
- `CR_PR_BASE=` — PR target branch (unset → auto-detected remote default branch).
- `CR_PR_AUTO_REBASE=1` — Step 8.0 auto-rebase + single `full` confirmation round (default ON; `0` defers when target moved).
- `CR_PR_DRAFT=0` — open PR as draft when `1`.
- `CR_PR_TITLE=` — explicit PR title (truncated to 70 chars).

## Procedure

1. **Step 0 — Capabilities & Configuration**: run protocol Step 0.
2. **Step 1 — Preflight**:
   - Resolve `REMOTE="${CR_PR_REMOTE:-origin}"` and `CR_PR_BASE` locally (`refs/remotes/$REMOTE/HEAD`, fallback `main` → `master`), set `PR_TARGET_REF="refs/remotes/$REMOTE/$CR_PR_BASE"`, and `BASE="${EXPLICIT_BASE:-$REMOTE/$CR_PR_BASE}"`.
   - Verify PR tooling: prefer T3 Code native `pull_request_*` tools (`pull_request_list`, `pull_request_create`, `pull_request_read`, `pull_request_update`, `link_pull_request`) — **including via protocol Step 0 Universal ACP Fallback (`T3_ACP_MCP_NODE` `acp-mcp-call <tool_name> '<json>'`) when not declared natively**. **Pre-flight repo check**: compare the target repository parsed from `git remote get-url "$REMOTE"` against the thread's bound repository. Only if BOTH native `pull_request_*` tools AND `T3_ACP_MCP_NODE` ACP fallback are unavailable OR `REMOTE` points to a different repository than the thread's bound repo (e.g. an upstream fork), verify `gh` CLI is installed and authenticated (`gh auth status`) and use `gh --repo <owner/repo>` instead of calling `pull_request_create` on the wrong repo.
   - Fetch base: `git fetch "$REMOTE" "$CR_PR_BASE" --quiet` (abort on failure).
   - Check `bash "$T3_STATE" tree-clean` prints `TREE=clean`.
   - Record `START=$(git rev-parse HEAD)` and `FEATURE_BRANCH=$(git branch --show-current)` (abort on detached HEAD or `FEATURE_BRANCH == $CR_PR_BASE`).
   - Verify `BASE` and `$PR_TARGET_REF` resolve.
   - **Base-currency gate** (`CR_LOOP_REQUIRE_REBASED=1`, runs BEFORE the explicit-`$BASE` coverage check so a stale branch always gets the rebase prompt first): require BOTH `git merge-base --is-ancestor "$BASE" HEAD` AND `git merge-base --is-ancestor "$PR_TARGET_REF" HEAD`; if stale, ask user **(A) Rebase first** (`git rebase "$PR_TARGET_REF"`, or `git rebase "$BASE"` when explicit) or **(B) Abort**. Never auto-rebase at preflight.
   - **PR diff coverage check**: compute `PR_MB=$(git merge-base "$PR_TARGET_REF" HEAD)` and `BASE_MB=$(git merge-base "$BASE" HEAD)`; verify `git merge-base --is-ancestor "$BASE_MB" "$PR_MB"`. When default `BASE` equals `$PR_TARGET_REF`, `BASE_MB == PR_MB` (works even with `CR_LOOP_REQUIRE_REBASED=0` when target is ahead). If an explicit `$EXPLICIT_BASE` sits strictly ahead of `$PR_MB`, abort so no `PR_MB..BASE_MB` commits escape review.
3. **Steps 2–7 — Review Loop**: run protocol Steps 2–7 with `BASE` (including Step 4r known-risk confirmation, convergence-only `confirmation-full`, per-class reopen breaker `CR_LOOP_MAX_CLASS_REOPENS=2`, hard cycle cap `CR_LOOP_MAX_ROUNDS=8`, and `diagnose` on stop; **NEVER** substitute `create_threads`/`t3_thread_launch` for `delegate_task` — use Universal ACP Fallback via `T3_ACP_MCP_NODE` if `delegate_task` is absent, else STOP). Capture the **immutable** `REVIEWED_BASE_SHA` (40-char commit SHA) from `mark-converged`'s `BASE_SHA=` output (or `t3-cr-state.sh release-state get`'s `CONVERGED_BASE_SHA=`). **Never** re-resolve a mutable ref like `$REMOTE/$CR_PR_BASE` for Step 8 coverage checks!
4. **Step 8 — Auto-Rebase, Coverage Check, Push & PR** (after convergence):

   ### 8.0 Pre-Rebase Checks, Release Intent & Post-Rebase Confirmation (`CR_PR_AUTO_REBASE != 0`)
   1. **Verify branch & HEAD BEFORE touching git history**: confirm `git branch --show-current == $FEATURE_BRANCH`, `tree-clean == TREE=clean`, and `git rev-parse HEAD == $LAST_REVIEWED_HEAD`. Also confirm `REVIEWED_BASE_SHA` is the immutable SHA from `release-state get` (`CONVERGED_BASE_SHA=`) / `mark-converged` (`BASE_SHA=`).
   2. **Re-fetch PR target & upstream feature branch**:
      - `git fetch "$REMOTE" "$CR_PR_BASE" --quiet` (defer `pr-deferred-fetch-failed` on error); `NEW_BASE_TIP=$(git rev-parse "$PR_TARGET_REF")`.
      - Check `bash "$T3_STATE" release-state get`. If upstream points to `$REMOTE/$FEATURE_BRANCH` and `PINNED_REMOTE_HEAD_SHA` is not yet persisted:
        - `git fetch "$REMOTE" "$FEATURE_BRANCH" --quiet`.
        - Set `PINNED_REMOTE_HEAD_SHA=$(git rev-parse "refs/remotes/$REMOTE/$FEATURE_BRANCH")` and verify `git merge-base --is-ancestor "$PINNED_REMOTE_HEAD_SHA" "$LAST_REVIEWED_HEAD"` (if not, remote has unseen commits → defer immediately with `push-rejected`).
   3. **Check whether rebase or coverage confirmation is needed (using immutable `$REVIEWED_BASE_SHA`)**:
      - Compute `PR_MB=$(git merge-base "$NEW_BASE_TIP" "$LAST_REVIEWED_HEAD")`. Do NOT re-resolve `$BASE`; use the persisted immutable `REVIEWED_BASE_SHA`.
      - If `git merge-base --is-ancestor "$NEW_BASE_TIP" "$LAST_REVIEWED_HEAD"` succeeds AND `git merge-base --is-ancestor "$REVIEWED_BASE_SHA" "$PR_MB"` succeeds: no rebase and no extra round needed; proceed to Preconditions.
      - **If `NEW_BASE_TIP` is NOT ancestor of `$LAST_REVIEWED_HEAD`**:
        - **Persist release intent BEFORE calling `git rebase`** so a crash right after rebase succeeds preserves the pre-rebase lease target and `REBASED_IN_8_0=1`:
          `bash "$T3_STATE" release-state set rel_pre_rebase_head="${PRE_REBASE_HEAD:-$LAST_REVIEWED_HEAD}" rel_pinned_remote_head_sha="${PINNED_REMOTE_HEAD_SHA:-}" rel_target_base_sha="$NEW_BASE_TIP" rel_rebased_in_8_0=1`.
        - Run `git rebase "$NEW_BASE_TIP"`.
        - On conflict: capture `git diff --name-only --diff-filter=U`, run `git rebase --abort`; clear `release-state` ONLY if no earlier 8.0 rebase had already succeeded in this cycle (prior `REBASED_IN_8_0 == 0` and `HEAD == PRE_REBASE_HEAD`); defer with `pr-deferred-rebase-conflict`.
        - On clean rebase: `rel_rebased_in_8_0=1` is already persisted; **update `BASE="$NEW_BASE_TIP"`** across the entire remainder of the flow.
      - **If `NEW_BASE_TIP` IS ancestor of `$LAST_REVIEWED_HEAD` but `$REVIEWED_BASE_SHA` is NOT an ancestor of `$PR_MB` (coverage gap or target rewind)**: do not rebase, **update `BASE="$NEW_BASE_TIP"`**.
      - **Run one `post-rebase-confirmation` round** (default single reviewer, `MODE=full` against updated `BASE="$NEW_BASE_TIP"` via protocol Steps 3b–3d):
        - **Mandatory 4r check BEFORE Clean/Dirty branching**: if `finish` returns `VERDICT=dirty` with `CONFIRMATION_NEW_P2_ONLY=1` (or `RISK_ACCEPTABLE=1` with low-ROI edge-case P2s and `P0=0 && P1=0`), execute protocol **Step 4r** FIRST while still on the reviewed `HEAD` and route strictly by `NEXT_ACTION=` (`converged` → `mark-converged --post-rebase` below; `needs-human` → protocol **4h** `ack-rules` then `mark-converged --post-rebase`; `fix-remaining` or user-declined → Dirty path below).
        - **Clean** (or P3-only with `SKIP_P3=1`, or acked `needs-human` via 4h, or `4r` `accept-risk --all` returning `NEXT_ACTION=converged`): run `bash "$T3_STATE" mark-converged --post-rebase --base "$NEW_BASE_TIP" --round "$ROUND_DIR"`, update `LAST_REVIEWED_HEAD=$REVIEWED_HEAD` and `REVIEWED_BASE_SHA=$NEW_BASE_TIP`, continue to Preconditions.
        - **Dirty** (unaccepted findings remain after any applicable 4r check): if `STOP_REQUIRED=1`, enter protocol **4c** on the untouched `HEAD`; otherwise fix (Steps 5–6) and return to **Step 3** using updated `BASE="$NEW_BASE_TIP"` to re-converge with **two full clean rounds** while keeping `rel_pinned_remote_head_sha` and `rel_rebased_in_8_0=1` persisted.

   ### Preconditions (Re-verified Immediately Before Push, Including `CR_PR_AUTO_REBASE=0`)
   - **(a)** `bash "$T3_STATE" tree-clean` prints `TREE=clean`.
   - **(b)** `[ "$(git branch --show-current)" = "$FEATURE_BRANCH" ]` and `[ "$(git rev-parse HEAD)" = "$LAST_REVIEWED_HEAD" ]`.
   - **(c)** `[ "$FEATURE_BRANCH" != "$CR_PR_BASE" ]`.
   - **(d)** Unless `REBASED_IN_8_0=1`, if upstream is set, `git merge-base --is-ancestor "$REVIEWED_BASE_SHA" "$UPSTREAM"`.
   - **(e) Unified pre-push PR target coverage check (using immutable `$REVIEWED_BASE_SHA`)**: re-fetch `git fetch "$REMOTE" "$CR_PR_BASE" --quiet`, resolve `PR_TARGET_TIP`, compute `PR_MB=$(git merge-base "$PR_TARGET_TIP" "$LAST_REVIEWED_HEAD")`. Require BOTH `git merge-base --is-ancestor "$PR_TARGET_TIP" "$LAST_REVIEWED_HEAD"` AND `git merge-base --is-ancestor "$REVIEWED_BASE_SHA" "$PR_MB"` (catches both target advance AND target rewind behind the actually reviewed baseline). Defer on failure.
   - **(f) Target repository verification**: confirm once more before pushing/creating PR whether T3 native PR tools match the target repo of `$REMOTE` (otherwise switch to `gh --repo <owner/repo>`).

   ### Push (Always Explicit Reviewed SHA Refspec)
   - Never `--no-verify`, never bare `--force`, never push `$CR_PR_BASE`.
   - **Upstream unset**: `git push "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"`, then immediately configure and verify local upstream tracking: `git branch --set-upstream-to="$REMOTE/$FEATURE_BRANCH" "$FEATURE_BRANCH" && git rev-parse --abbrev-ref --symbolic-full-name '@{u}'` (`git push -u` with a raw SHA refspec does not set `@{u}`).
   - **Upstream is `$REMOTE/$FEATURE_BRANCH` and `REBASED_IN_8_0=0`**: `git push "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"`.
   - **Upstream is `$REMOTE/$FEATURE_BRANCH` and `REBASED_IN_8_0=1`**: block for explicit user confirmation quoting BOTH `PINNED_REMOTE_HEAD_SHA` and `LAST_REVIEWED_HEAD`:
     - **(A) Force-update PR**: immediately AFTER user confirms and BEFORE pushing, **re-verify preconditions (a), (b), and (e)** (`tree-clean`, `HEAD == $LAST_REVIEWED_HEAD`, and re-fetched PR target tip coverage against immutable `$REVIEWED_BASE_SHA` — defer if anything drifted while awaiting consent), then run `git push --force-with-lease="refs/heads/$FEATURE_BRANCH:$PINNED_REMOTE_HEAD_SHA" "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"`.
     - **(B) Skip push**: defer with `pr-deferred-force-push-declined`.
   - Clear persisted release state (`bash "$T3_STATE" release-state clear`) once push succeeds.

   ### Open / Update PR & Verify via `pull_request_read`
   - **T3 native PR path (including Universal ACP Fallback via `T3_ACP_MCP_NODE` when not declared natively)** (used whenever native or ACP `pull_request_*` tools are available AND target repo matches thread's bound repo):
     1. Call `pull_request_list(state: "open")` to check for an existing open PR matching `$FEATURE_BRANCH` → `$CR_PR_BASE`.
     2. If none exists, call `pull_request_create(base: "$CR_PR_BASE", title: "$PR_TITLE", body: "$PR_BODY", draft: <CR_PR_DRAFT==1>)` (`pull_request_create` auto-links the PR; if it returns an already-open PR, treat it as existing). If an existing PR was found in step 1, call `link_pull_request` so T3 tracks it; whenever any classes were marked `accepted-risk` via Step 4r, read the existing body via `pull_request_read(include: ["body"])`, upsert `## 已知风险 (Accepted Risks)` while preserving all other sections, and update via `pull_request_update(number: <PR_NUMBER>, body: ...)`.
     3. **Mandatory post-create/lookup verification**: call `pull_request_read(repository: "<owner/repo>", number: <PR_NUMBER>, include: ["body"])` and verify `baseBranch == "$CR_PR_BASE"`, `headBranch == "$FEATURE_BRANCH"`, `headSha == "$LAST_REVIEWED_HEAD"`, and (when 4r risks were accepted) that `## 已知风险 (Accepted Risks)` is present in the PR body. Surface any mismatch immediately.
   - **`gh` CLI fallback** (only when target repo differs from thread's bound repo, OR when target repo matches and that PR operation is confirmed unavailable via BOTH native `pull_request_*` tools AND Step 0 Universal ACP Fallback `T3_ACP_MCP_NODE` `acp-mcp-call`):
     Check `gh pr list --repo <owner/repo> --head "$FEATURE_BRANCH" --base "$CR_PR_BASE" --state open --json number,url,headRefOid`; if missing, write PR body to a temp file and run `gh pr create --repo <owner/repo> --base "$CR_PR_BASE" --head "$FEATURE_BRANCH" [--draft] --title "$PR_TITLE" --body-file "$PR_BODY_FILE"`; if an existing open PR is found and any classes were marked `accepted-risk` via Step 4r, fetch its body (`gh pr view <PR_NUMBER> --repo <owner/repo> --json body -q .body`), upsert `## 已知风险 (Accepted Risks)` while preserving all other sections, update via `gh pr edit <PR_NUMBER> --repo <owner/repo> --body-file "$PR_BODY_FILE"`, and read back to confirm. Verify `headRefOid == "$LAST_REVIEWED_HEAD"` and call `link_pull_request` if available.
   - **PR body sections**: `## Summary`, `## Test plan` (actual commands run + results), `## Multi-Model Review` (rounds, participating models, classes, codified artifacts), `## 已知风险 (Accepted Risks)` (include whenever any classes were marked `accepted-risk` via Step 4r, listing `Cn`, trigger condition, and Chinese business impact), and `## 业务影响` (exact Chinese business-impact summary from protocol 9b).
   - Clean up `.cr-loop-handoff-round-*.md` only after push + PR verification succeed; preserve worktree and ledger.

5. **Step 9 — Report / Handoff**: protocol Step 9 lines plus `Rebase status`, `Push status`, `PR status` (verified URL), `Worktree status: preserved at <pwd>`.
