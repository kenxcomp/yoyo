# t3-cr-loop-pr Rebase, Force-Push & `gh` Fallback Reference (On-Demand Only)

Read this file **ONLY** when Step 8.0 requires rebasing/post-rebase confirmation, when updating an existing upstream PR after a rebase (`REBASED_IN_8_0=1`), or when falling back to `gh` CLI.

---

## A. Step 8.0 Rebase, Release Intent & Post-Rebase Confirmation (`CR_PR_AUTO_REBASE != 0`)

1. **Before touching git history**: verify `git branch --show-current == $FEATURE_BRANCH`, `tree-clean == TREE=clean`, `HEAD == $LAST_REVIEWED_HEAD`, and immutable `REVIEWED_BASE_SHA` from `mark-converged` / `release-state get`.
2. **Re-fetch & pin upstream**:
   - `git fetch "$REMOTE" "$CR_PR_BASE" --quiet` (defer `pr-deferred-fetch-failed` on error); `NEW_BASE_TIP=$(git rev-parse "$PR_TARGET_REF")`.
   - Check `release-state get`: if upstream is `$REMOTE/$FEATURE_BRANCH` and `PINNED_REMOTE_HEAD_SHA` is unset, fetch `$REMOTE/$FEATURE_BRANCH`, set `PINNED_REMOTE_HEAD_SHA=$(git rev-parse "refs/remotes/$REMOTE/$FEATURE_BRANCH")`, and require `git merge-base --is-ancestor "$PINNED_REMOTE_HEAD_SHA" "$LAST_REVIEWED_HEAD"` (else defer `push-rejected`).
3. **If `NEW_BASE_TIP` is NOT ancestor of `$LAST_REVIEWED_HEAD`**:
   - Persist release intent BEFORE rebasing:
     `bash "$T3_STATE" release-state set rel_pre_rebase_head="${PRE_REBASE_HEAD:-$LAST_REVIEWED_HEAD}" rel_pinned_remote_head_sha="${PINNED_REMOTE_HEAD_SHA:-}" rel_target_base_sha="$NEW_BASE_TIP" rel_rebased_in_8_0=1`
   - Run `git rebase "$NEW_BASE_TIP"`.
   - On conflict: capture `git diff --name-only --diff-filter=U`, run `git rebase --abort`; clear `release-state` ONLY if prior `REBASED_IN_8_0 == 0` and `HEAD == PRE_REBASE_HEAD`; defer `pr-deferred-rebase-conflict`.
   - On clean rebase: update `BASE="$NEW_BASE_TIP"` for the rest of the flow.
4. **If `NEW_BASE_TIP` IS ancestor of `$LAST_REVIEWED_HEAD` but `$REVIEWED_BASE_SHA` is NOT ancestor of `$PR_MB` (coverage gap / target rewind)**: do not rebase; update `BASE="$NEW_BASE_TIP"`.
5. **Run 1 `post-rebase-confirmation` round** (refresh via Step 3b as a new batch, default single reviewer, `MODE=full` against `BASE="$NEW_BASE_TIP"`):
   - If `finish` returns `VERDICT=dirty` with `CONFIRMATION_NEW_P2_ONLY=1` or low-ROI `RISK_ACCEPTABLE=1` (`P0=0 && P1=0`), run `edge-cases.md` Step **4r** FIRST on untouched `HEAD` and route by `NEXT_ACTION=`.
   - **Clean** (or P3-only with `SKIP_P3=1`, acked `4h`, or `4r` `NEXT_ACTION=converged`): run `bash "$T3_STATE" mark-converged --post-rebase --base "$NEW_BASE_TIP" --round "$ROUND_DIR"`, update `LAST_REVIEWED_HEAD=$REVIEWED_HEAD` and `REVIEWED_BASE_SHA=$NEW_BASE_TIP`, continue to **Step 8.1**.
   - **Dirty** (unaccepted findings remain): if `STOP_REQUIRED=1`, enter `edge-cases.md` **4c** on untouched `HEAD`; else fix (Steps 5–6) and return to Step 3 with `BASE="$NEW_BASE_TIP"` (keeping `rel_pinned_remote_head_sha` & `rel_rebased_in_8_0=1` persisted) to re-converge with 2 full clean rounds.

---

## B. Force-With-Lease Consent (`REBASED_IN_8_0=1` on Existing Upstream)

Block for explicit user confirmation quoting BOTH `PINNED_REMOTE_HEAD_SHA` and `LAST_REVIEWED_HEAD`:
- **(A) Force-update PR**: immediately AFTER consent and BEFORE pushing, re-verify `verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD"` and re-fetched PR target coverage (defer if anything drifted while awaiting consent), then run:
  `git push --force-with-lease="refs/heads/$FEATURE_BRANCH:$PINNED_REMOTE_HEAD_SHA" "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"`
- **(B) Skip push**: defer with `pr-deferred-force-push-declined`.

---

## C. `gh` CLI Fallback (Only When Target Repo Differs OR Both Native & ACP `pull_request_*` Are Unavailable)

1. Check existing PR: `gh pr list --repo <owner/repo> --head "$FEATURE_BRANCH" --base "$CR_PR_BASE" --state open --json number,url,headRefOid`.
2. **Create**: write body to temp file and run `gh pr create --repo <owner/repo> --base "$CR_PR_BASE" --head "$FEATURE_BRANCH" [--draft] --title "$PR_TITLE" --body-file "$PR_BODY_FILE"`.
3. **Update existing**: FIRST fetch `gh pr view <PR_NUMBER> --repo <owner/repo> --json baseRefName,headRefName,headRefOid,body` and verify `baseRefName == "$CR_PR_BASE"`, `headRefName == "$FEATURE_BRANCH"`, `headRefOid == "$LAST_REVIEWED_HEAD"` BEFORE modifying (surface any mismatch immediately). Upsert `## Test plan` (two-tier verification bound to `LAST_REVIEWED_HEAD`) and, if 4r risks were accepted, `## 已知风险 (Accepted Risks)` while preserving all other sections; update via `gh pr edit <PR_NUMBER> --repo <owner/repo> --body-file "$PR_BODY_FILE"`.
4. **Mandatory read-back**: run `gh pr view <PR_NUMBER> --repo <owner/repo> --json baseRefName,headRefName,headRefOid,body` and verify `baseRefName`, `headRefName`, `headRefOid == "$LAST_REVIEWED_HEAD"`, two-tier `## Test plan` matching `LAST_REVIEWED_HEAD`, and every accepted `Cn` class (trigger + Chinese business impact) when 4r risks exist. Call `link_pull_request` if available.
