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
4. **If `NEW_BASE_TIP` IS ancestor of `$LAST_REVIEWED_HEAD` but `$REVIEWED_BASE_SHA` is NOT ancestor of `$PR_MB` (coverage gap / target rewind)**: do not rebase; update `BASE="$NEW_BASE_TIP"`; skip Step 5a and proceed directly to **Step 5b**.
5. **Post-rebase gate (`BASE="$NEW_BASE_TIP"`)**:
   - **5a. Deterministic non-rule doc fast-pass (ONLY after a clean Step 3 rebase)**:
     - Capture `REBASED_HEAD=$(git rev-parse HEAD)` and run:
       `bash "$T3_STATE" post-rebase-check --old-base "$REVIEWED_BASE_SHA" --new-base "$NEW_BASE_TIP" --pre-head "$LAST_REVIEWED_HEAD" --head "$REBASED_HEAD"`
     - Fast-pass requires **ALL 6 machine-verified invariants simultaneously (AND, fail-closed)**:
       1. Monotonic base advancement (`$REVIEWED_BASE_SHA` ancestor of `$NEW_BASE_TIP`, `$NEW_BASE_TIP` ancestor of `$REBASED_HEAD`, `$REVIEWED_BASE_SHA` ancestor of `$LAST_REVIEWED_HEAD`, non-equal bases).
       2. Non-empty `old..new` diff where every changed file (including both rename endpoints via `-M` and regular `100644` mode only) matches the narrow explicit non-rule doc whitelist (`.trellis/tasks/**`, `docs/**`, `README*.md`, `CHANGELOG.md`).
       3. Zero files hit the hard blacklist: any authoritative rule file (`REVIEW.md`, `AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md` at any depth — verified via `review-rules.sh` + case-insensitive basename check), `.t3-cr-loop.json`, `.t3-test-policy.json`, `.github/**`, `scripts/**`, `.gitattributes`/`.gitignore`/`.gitmodules`, or any source/test/build/config file.
       4. Branch has no unconfirmed rule-file edits (`RULES_NEED_HUMAN=0`).
       5. Complete path disjointness between `old..new` and the branch diff (`old..pre` / `new..head`).
       6. Strict zero net semantic drift: normalized `--raw` and `--binary` diffs of `old..pre` and `new..head` are byte-identical.
     - **If `FAST_PASS=1`**: run `bash "$T3_STATE" mark-converged --post-rebase-fast-pass --base "$NEW_BASE_TIP"` (independently re-verifies all 6 invariants against recorded convergence state plus clean tree / no open active round / matching `rel_target_base_sha`, and appends a transparent `post-rebase fast-pass` entry with the complete `oldBase..newBase` file list to `ledger.md`):
       - **Only if exit status is `0` AND output confirms `CONVERGED=$REBASED_HEAD`, `BASE_SHA=$NEW_BASE_TIP`, `POST_REBASE_FAST_PASS=1`**: update `LAST_REVIEWED_HEAD="$REBASED_HEAD"` and `REVIEWED_BASE_SHA="$NEW_BASE_TIP"`, and continue directly to **Step 8.1** (`verify-final-gate` + final verification are NEVER skipped).
       - **If `mark-converged --post-rebase-fast-pass` rejects (non-zero exit or mismatched receipt)**: keep prior `LAST_REVIEWED_HEAD` / `REVIEWED_BASE_SHA` untouched and do **NOT** proceed to Step 8.1:
         - For **shared precondition failures** (open active round, dirty working tree, missing/invalid prior convergence, or `rel_target_base_sha != $NEW_BASE_TIP`): resolve/recover the precondition first — or stop/defer if unrecoverable — and do **NOT** start **Step 5b** while a shared precondition is broken.
         - Only when all shared preconditions hold and the refusal is a fast-pass-only invariant failure (e.g. concurrent drift caught on re-check): fall back to **Step 5b**.
     - **If `FAST_PASS=0`** (any rejection reason, e.g. `rule-file-changed`, `blacklisted-path`, `non-doc-path`, `path-overlap`, `patch-drift`, `non-ancestor-base`, `branch-rules-need-human`): proceed to **Step 5b** (after verifying shared preconditions hold; when `RULE_ONLY_REBASE=1` is reported alongside `FAST_PASS=0`, still run Step 5b).
   - **5b. Run 1 `post-rebase-confirmation` round** (refresh via Step 3b as a new batch, default single reviewer, `MODE=full` against `BASE="$NEW_BASE_TIP"`):
     - If `finish` returns `VERDICT=dirty` with `RISK_PROMPT_MANDATORY=1` (including reopened P2s with `P0=0 && P1=0`) or low-ROI `RISK_ACCEPTABLE=1` (`P0=0 && P1=0`), run `edge-cases.md` Step **4r** FIRST on untouched `HEAD` and route by `NEXT_ACTION=`. When `STOP_REQUIRED=1` (`STOP_REASON=max-cycles-reached`) is also emitted at branch cycle cap, only `(A) accept-risk --all` on untouched `HEAD` can close via `--post-rebase`; do NOT edit/fix in place (cannot start a 3rd cycle) — route any unaccepted finding to `edge-cases.md` Step **4c**.
     - **Clean** (or P3-only with `SKIP_P3=1`, acked `4h`, or `4r` `NEXT_ACTION=converged`): run `bash "$T3_STATE" mark-converged --post-rebase --base "$NEW_BASE_TIP" --round "$ROUND_DIR"`. **Only if exit status is `0` AND output confirms `CONVERGED=$REVIEWED_HEAD` and `BASE_SHA=$NEW_BASE_TIP`**, update `LAST_REVIEWED_HEAD=$REVIEWED_HEAD` and `REVIEWED_BASE_SHA=$NEW_BASE_TIP` and continue to **Step 8.1**; on refusal/failure, keep prior state untouched and stop/recover.
     - **Dirty** (unaccepted findings remain): if `STOP_REQUIRED=1`, enter `edge-cases.md` **4c** on untouched `HEAD`; else fix (Steps 5–6) and return to Step 3 with `BASE="$NEW_BASE_TIP"` (keeping `rel_pinned_remote_head_sha` & `rel_rebased_in_8_0=1` persisted) to re-converge with 2 full clean rounds.

---

## B. Force-With-Lease Consent (`REBASED_IN_8_0=1` on Existing Upstream)

Block for explicit confirmation quoting BOTH `PINNED_REMOTE_HEAD_SHA` and `LAST_REVIEWED_HEAD` (orchestrated: escalate via `decision.required` in English to coordinator/dispatcher; standalone: ask user directly):
- **(A) Force-update PR**: immediately AFTER consent and BEFORE pushing, re-verify `verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD"` and re-fetched PR target coverage (defer if anything drifted while awaiting consent), then run:
  `git push --force-with-lease="refs/heads/$FEATURE_BRANCH:$PINNED_REMOTE_HEAD_SHA" "$REMOTE" "$LAST_REVIEWED_HEAD:refs/heads/$FEATURE_BRANCH"`
  A task with the visual gate of T3 Workflow uses `t3-visual-gate.py push --remote "$REMOTE" --commit "$LAST_REVIEWED_HEAD" --branch "$FEATURE_BRANCH" --force-with-lease "refs/heads/$FEATURE_BRANCH:$PINNED_REMOTE_HEAD_SHA"` instead.
- **(B) Skip push**: defer with `pr-deferred-force-push-declined`.

---

## C. `gh` CLI Fallback (Only When Target Repo Differs OR Both Native & ACP `pull_request_*` Are Unavailable)

1. Check existing PR: `gh pr list --repo <owner/repo> --head "$FEATURE_BRANCH" --base "$CR_PR_BASE" --state open --json number,url,headRefOid`.
2. **Create**: write body to temp file and run `gh pr create --repo <owner/repo> --base "$CR_PR_BASE" --head "$FEATURE_BRANCH" [--draft] --title "$PR_TITLE" --body-file "$PR_BODY_FILE"`.
3. **Update existing**: FIRST fetch `gh pr view <PR_NUMBER> --repo <owner/repo> --json baseRefName,headRefName,headRefOid,body` and verify `baseRefName == "$CR_PR_BASE"`, `headRefName == "$FEATURE_BRANCH"`, `headRefOid == "$LAST_REVIEWED_HEAD"` BEFORE modifying (surface any mismatch immediately). Upsert `## Test plan` (two-tier verification bound to `LAST_REVIEWED_HEAD`), treat `## Accepted Risks` and legacy `## 已知风险 (Accepted Risks)` as the same section (replacing any legacy heading with `## Accepted Risks` when 4r risks were accepted, or removing stale risk disclosures if none remain), and treat `## Business Impact` and legacy `## 业务影响` as the same section (replacing any legacy heading with `## Business Impact`) while preserving unrelated sections; update via `gh pr edit <PR_NUMBER> --repo <owner/repo> --body-file "$PR_BODY_FILE"`.
4. **Mandatory read-back**: run `gh pr view <PR_NUMBER> --repo <owner/repo> --json baseRefName,headRefName,headRefOid,body` and verify `baseRefName`, `headRefName`, `headRefOid == "$LAST_REVIEWED_HEAD"`, two-tier `## Test plan` matching `LAST_REVIEWED_HEAD`, no duplicate/stale legacy `## 已知风险 (Accepted Risks)` or `## 业务影响` headings, and every accepted `Cn` class (trigger + business impact) when 4r risks exist. Call `link_pull_request` if available.
