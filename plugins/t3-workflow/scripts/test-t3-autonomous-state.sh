#!/usr/bin/env bash
# test-t3-autonomous-state.sh — comprehensive unit & safety regression suite for
# plugins/t3-workflow/scripts/t3-autonomous-state.sh (v1.5.1).
#
# Usage: bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh   (exit 0 = all pass)
# Compatible with macOS bash 3.2 (set -u).

set -u
HERE=$(cd "$(dirname "$0")" && pwd -P)
AUTO_STATE="$HERE/t3-autonomous-state.sh"
WF_STATE="$HERE/t3-workflow-state.sh"
WF_INSTALL="$HERE/install-skills.sh"
REPO_ROOT=$(cd "$HERE/../../.." && pwd -P)
CR_STATE="$REPO_ROOT/plugins/t3-cr-loop/scripts/t3-cr-state.sh"

TMP=$(mktemp -d "${TMPDIR:-/tmp}/t3-auto-test.XXXXXX") || exit 2
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME"
export T3_AUTONOMOUS_STATE_DIR="$TMP/autonomous-home"

PASS=0; FAIL=0
ok()     { PASS=$((PASS + 1)); }
bad()    { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$*"; }
expect() { if [ "$2" = "$3" ]; then ok; else bad "$1: expected '$2', got '$3'"; fi; }
kv()     { sed -n "s/^$1=//p" | head -n 1; }

# Create two independent repos + a linked worktree on repo1
REPO1="$TMP/repo1"
WT1="$TMP/repo1-wt1"
REPO2="$TMP/repo2"
mkdir -p "$REPO1" "$REPO2"
(
  cd "$REPO1" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name T
  printf 'hello\n' > app.txt && git add app.txt && git commit -qm base
  git worktree add -q -b feat/task-a "$WT1" main
) || exit 2
(
  cd "$REPO2" || exit 2
  git init -q -b main . && git config user.email t@example.invalid && git config user.name T
  printf 'other\n' > app.txt && git add app.txt && git commit -qm base
) || exit 2

SHA_HEAD="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SHA_OLD="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

# ==============================================================================
# 1. Non-autonomous baseline: zero files created, fail-closed manual-required
# ==============================================================================
cd "$REPO1" || exit 2
p0=$(bash "$AUTO_STATE" path)
expect "pre-enable path reports EXISTS=0" "0" "$(printf '%s\n' "$p0" | kv EXISTS)"
s0=$(bash "$AUTO_STATE" status)
expect "pre-enable status reports ACTIVE=0" "0" "$(printf '%s\n' "$s0" | kv ACTIVE)"
ev0=$(bash "$AUTO_STATE" evaluate-risk --json '{"category":"cr-4r-known-risk","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"rulesPending":false,"affectsUxInteraction":false,"riskFp":"1234567890abcdef"}')
rc_ev0=$?
expect "pre-enable evaluate-risk exits 1 manual-required" "1:0:manual-required" "$rc_ev0:$(printf '%s\n' "$ev0" | kv ALLOWED):$(printf '%s\n' "$ev0" | kv DECISION)"
bash "$AUTO_STATE" record-decision --session "auto-20261206T000000Z-12345678" --json '{"category":"cr-4r-known-risk","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"riskFp":"1234567890abcdef","threadId":"t1","threadLink":"[t1](thread://t1)","summary":"s","availableOptions":["A","B"],"recommendedChoice":"c","rationale":"r","evidence":{"riskFp":"1234567890abcdef"}}' >/dev/null 2>&1
expect "pre-enable record-decision fails closed (exit 2)" "2" "$?"
[ ! -e "$T3_AUTONOMOUS_STATE_DIR" ] && ok || bad "read-only pre-enable commands created state directory!"

# ==============================================================================
# 2. Enable, idempotency, git-status cleanliness, cross-worktree & multi-repo isolation
# ==============================================================================
en1=$(bash "$AUTO_STATE" enable \
  --coordinator "coord-alpha" \
  --coordinator-link "[Coord Alpha](thread://coord-alpha)" \
  --target-branch "release/2.0" \
  --interval-ms 3600000 \
  --note "overnight run")
expect "enable succeeds with ACTIVE=1, ALREADY_ACTIVE=0, default allowMergeTargets=release/2.0" \
  "0:1:0:release/2.0" \
  "$?:$(printf '%s\n' "$en1" | kv ACTIVE):$(printf '%s\n' "$en1" | kv ALREADY_ACTIVE):$(printf '%s\n' "$en1" | kv ALLOW_MERGE_TARGETS)"
SID1=$(printf '%s\n' "$en1" | kv SESSION_ID)
SF1=$(printf '%s\n' "$en1" | kv STATE_FILE)
[ -n "$SID1" ] && [ -f "$SF1" ] && ok || bad "missing SESSION_ID or STATE_FILE after enable"

# Business repo git status & tree-clean MUST stay 100% clean
porc1=$(git status --porcelain=v1 --untracked-files=all --ignored=traditional --ignore-submodules=none)
expect "repo1 git status completely clean after enable" "" "$porc1"
if [ -f "$CR_STATE" ]; then
  expect "repo1 t3-cr-state tree-clean stays clean" "TREE=clean" "$(cd "$WT1" && bash "$CR_STATE" tree-clean | head -n 1)"
fi

# Repeat enable is idempotent (same SESSION_ID, ALREADY_ACTIVE=1)
en1_dup=$(bash "$AUTO_STATE" enable --coordinator "coord-alpha" --target-branch "release/2.0")
expect "repeat enable is idempotent and preserves SESSION_ID" \
  "0:1:$SID1" \
  "$?:$(printf '%s\n' "$en1_dup" | kv ALREADY_ACTIVE):$(printf '%s\n' "$en1_dup" | kv SESSION_ID)"

# Cross-worktree visibility: linked WT1 sees REPO1's active session automatically
cd "$WT1" || exit 2
s_wt1=$(bash "$AUTO_STATE" status)
expect "linked worktree automatically discovers active session" "1:$SID1" "$(printf '%s\n' "$s_wt1" | kv ACTIVE):$(printf '%s\n' "$s_wt1" | kv SESSION_ID)"

# Multi-project isolation: REPO2 remains completely inactive
cd "$REPO2" || exit 2
s_r2=$(bash "$AUTO_STATE" status)
expect "repo2 stays isolated and inactive" "0" "$(printf '%s\n' "$s_r2" | kv ACTIVE)"

# ==============================================================================
# 3. Schedule task binding & fail-closed cleanup check on disable
# ==============================================================================
cd "$REPO1" || exit 2
bs1=$(bash "$AUTO_STATE" bind-schedule --session "$SID1" --scheduled-task-id "sched-1001" --next-run-at "2026-12-06T22:00:00Z")
expect "bind-schedule succeeds" "0:sched-1001" "$?:$(printf '%s\n' "$bs1" | kv SCHEDULED_TASK_ID)"
# Re-binding same id is idempotent; different id fails closed
bash "$AUTO_STATE" bind-schedule --session "$SID1" --scheduled-task-id "sched-1001" >/dev/null
expect "bind-schedule same id is idempotent" "0" "$?"
bash "$AUTO_STATE" bind-schedule --session "$SID1" --scheduled-task-id "sched-9999" >/dev/null 2>&1
expect "bind-schedule refuses overwriting with different scheduledTaskId" "2" "$?"

# Disable MUST fail closed if scheduledTaskId is bound and no cleanup status is given
bash "$AUTO_STATE" disable --session "$SID1" >/dev/null 2>&1
expect "disable fails closed without --schedule-cleanup-status when scheduledTaskId bound" "2" "$?"
bash "$AUTO_STATE" disable --session "$SID1" --schedule-cleanup-status none >/dev/null 2>&1
expect "disable fails closed with --schedule-cleanup-status none when scheduledTaskId bound" "2" "$?"

# ==============================================================================
# 4. Decision evaluation, mandatory availableOptions[], and riskLevel tagging
# ==============================================================================
# 4a. Valid cr-4r-known-risk (low risk)
ev_4r_ok=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json '{"category":"cr-4r-known-risk","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"rulesPending":false,"affectsUxInteraction":false,"riskFp":"abcdef0123456789"}')
expect "cr-4r-known-risk allowed with riskLevel=low when P0=0 P1=0 RISK_ACCEPTABLE=1" "0:1:low:auto-allow" "$?:$(printf '%s\n' "$ev_4r_ok" | kv ALLOWED):$(printf '%s\n' "$ev_4r_ok" | kv RISK_LEVEL):$(printf '%s\n' "$ev_4r_ok" | kv DECISION)"

# Mandatory availableOptions[] validation (fail-closed exit 2 if missing/empty/blank)
bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"cr-4r-known-risk\",\"affectsBusinessFlow\":false,\"p0Count\":0,\"p1Count\":0,\"riskAcceptable\":true,\"rulesPending\":false,\"affectsUxInteraction\":false,\"riskFp\":\"abcdef0123456789\",\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"summary\":\"missing opts\",\"recommendedChoice\":\"accept-risk --all\",\"rationale\":\"r\",\"evidence\":{\"riskFp\":\"abcdef0123456789\"}}" >/dev/null 2>&1
expect "record-decision fails closed when availableOptions is missing" "2" "$?"
bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"cr-4r-known-risk\",\"affectsBusinessFlow\":false,\"p0Count\":0,\"p1Count\":0,\"riskAcceptable\":true,\"rulesPending\":false,\"affectsUxInteraction\":false,\"riskFp\":\"abcdef0123456789\",\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"summary\":\"empty opts\",\"availableOptions\":[],\"recommendedChoice\":\"accept-risk --all\",\"rationale\":\"r\",\"evidence\":{\"riskFp\":\"abcdef0123456789\"}}" >/dev/null 2>&1
expect "record-decision fails closed when availableOptions is empty" "2" "$?"
bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"cr-4r-known-risk\",\"affectsBusinessFlow\":false,\"p0Count\":0,\"p1Count\":0,\"riskAcceptable\":true,\"rulesPending\":false,\"affectsUxInteraction\":false,\"riskFp\":\"abcdef0123456789\",\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"summary\":\"blank opt\",\"availableOptions\":[\"  \"],\"recommendedChoice\":\"accept-risk --all\",\"rationale\":\"r\",\"evidence\":{\"riskFp\":\"abcdef0123456789\"}}" >/dev/null 2>&1
expect "record-decision fails closed when availableOptions contains blank string" "2" "$?"

rd_4r=$(bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"cr-4r-known-risk\",\"affectsBusinessFlow\":false,\"p0Count\":0,\"p1Count\":0,\"riskAcceptable\":true,\"rulesPending\":false,\"affectsUxInteraction\":false,\"riskFp\":\"abcdef0123456789\",\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"branch\":\"feat/task-a\",\"stage\":\"stage3-cr-pr\",\"summary\":\"P2 边界空输入格式化提示\",\"availableOptions\":[\"方案 A：标记为已知风险并直接收敛（推荐）\",\"方案 B：仅接受部分低 ROI 项并修复其余\",\"方案 C：全部回炉修复\"],\"recommendedChoice\":\"方案 A：accept-risk --all\",\"rationale\":\"P0=0/P1=0，零错写影响，修复 ROI 极低\",\"dedupeKey\":\"4r-abcdef0123456789\",\"evidence\":{\"riskFp\":\"abcdef0123456789\",\"headSha\":\"$SHA_HEAD\",\"classes\":[\"C3\"],\"ledgerPath\":\".git/t3-cr-loop/feat__task-a/ledger.md\"}}")
expect "record-decision logs AD-001 with RISK_LEVEL=low for cr-4r-known-risk" "0:AD-001:0:low" "$?:$(printf '%s\n' "$rd_4r" | kv DECISION_ID):$(printf '%s\n' "$rd_4r" | kv DEDUPLICATED):$(printf '%s\n' "$rd_4r" | kv RISK_LEVEL)"

# Deduplication on identical dedupeKey
rd_4r_dup=$(bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"cr-4r-known-risk\",\"affectsBusinessFlow\":false,\"p0Count\":0,\"p1Count\":0,\"riskAcceptable\":true,\"rulesPending\":false,\"affectsUxInteraction\":false,\"riskFp\":\"abcdef0123456789\",\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"branch\":\"feat/task-a\",\"stage\":\"stage3-cr-pr\",\"summary\":\"P2 边界空输入格式化提示\",\"availableOptions\":[\"方案 A\",\"方案 B\"],\"recommendedChoice\":\"accept-risk --all\",\"rationale\":\"retry\",\"dedupeKey\":\"4r-abcdef0123456789\",\"evidence\":{\"riskFp\":\"abcdef0123456789\"}}")
expect "record-decision deduplicates identical dedupeKey" "0:1:AD-001" "$?:$(printf '%s\n' "$rd_4r_dup" | kv DEDUPLICATED):$(printf '%s\n' "$rd_4r_dup" | kv DECISION_ID)"

# 4b. Stage 1->2 & Stage 2->3 advancement
rd_s12=$(bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"stage-advance-1-to-2\",\"affectsBusinessFlow\":false,\"stageReady\":true,\"implementationAuthorized\":true,\"threadId\":\"th-b\",\"threadLink\":\"[Task B](thread://th-b)\",\"branch\":\"feat/task-b\",\"stage\":\"stage1-planning\",\"summary\":\"Stage 1 规划落盘就绪，推进 Stage 2\",\"availableOptions\":[\"推进 Stage 2 实施（推荐）\",\"暂停在规划阶段等待人工复审\"],\"recommendedChoice\":\"发送 Stage 2 freshContext 卡\",\"rationale\":\"implementationAuthorized=true 且 READY=1\",\"evidence\":{\"planCommitSha\":\"$SHA_HEAD\",\"readyFlag\":\"READY=1\"}}")
expect "stage-advance-1-to-2 allowed & recorded as AD-002" "0:AD-002" "$?:$(printf '%s\n' "$rd_s12" | kv DECISION_ID)"

rd_s23=$(bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"stage-advance-2-to-3\",\"affectsBusinessFlow\":false,\"stageReady\":true,\"calibrationStatus\":\"passed-with-notes\",\"threadId\":\"th-b\",\"threadLink\":\"[Task B](thread://th-b)\",\"branch\":\"feat/task-b\",\"stage\":\"stage2-calibrated\",\"summary\":\"Plan 校准通过，推进 Stage 3 CR\",\"availableOptions\":[\"推进 Stage 3 CR 与发 PR（推荐）\",\"退回 Stage 2 补改 minorAdjustments\"],\"recommendedChoice\":\"发送 Stage 3 freshContext 卡\",\"rationale\":\"calibrationStatus=passed-with-notes 且 READY=1\",\"evidence\":{\"implementedSha\":\"$SHA_HEAD\",\"calibrationStatus\":\"passed-with-notes\"}}")
expect "stage-advance-2-to-3 allowed & recorded as AD-003" "0:AD-003" "$?:$(printf '%s\n' "$rd_s23" | kv DECISION_ID)"

# 4c. low-risk-tech-confirm (clear-low -> low; uncertain -> still auto-allow with medium tag!)
ev_tc=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json '{"category":"low-risk-tech-confirm","affectsBusinessFlow":false,"affectsUxInteraction":false,"isDestructive":false,"touchesRulesOrAuth":false,"riskConfidence":"clear-low"}')
expect "low-risk-tech-confirm allowed with low risk when clear-low" "0:1:low:auto-allow" "$?:$(printf '%s\n' "$ev_tc" | kv ALLOWED):$(printf '%s\n' "$ev_tc" | kv RISK_LEVEL):$(printf '%s\n' "$ev_tc" | kv DECISION)"
ev_tc_unc=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json '{"category":"low-risk-tech-confirm","affectsBusinessFlow":false,"affectsUxInteraction":false,"isDestructive":false,"touchesRulesOrAuth":false,"riskConfidence":"uncertain"}')
expect "low-risk-tech-confirm with uncertain confidence auto-allows with medium tag" "0:1:medium:auto-allow" "$?:$(printf '%s\n' "$ev_tc_unc" | kv ALLOWED):$(printf '%s\n' "$ev_tc_unc" | kv RISK_LEVEL):$(printf '%s\n' "$ev_tc_unc" | kv DECISION)"

# ==============================================================================
# 5. PR Auto-Merge allowlist & exact-SHA Codex Review + CI objective readiness gates
# ==============================================================================
# 5a. Valid whitelisted PR (base=release/2.0, exact headSha == codexReviewHeadSha, clean, CI passed)
ev_pr_ok=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}")
expect "pr-auto-merge allowed for whitelisted target + clean Codex Review on exact SHA + CI pass" \
  "0:1:low:auto-allow" "$?:$(printf '%s\n' "$ev_pr_ok" | kv ALLOWED):$(printf '%s\n' "$ev_pr_ok" | kv RISK_LEVEL):$(printf '%s\n' "$ev_pr_ok" | kv DECISION)"

rd_pr=$(bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true,\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"branch\":\"feat/task-a\",\"stage\":\"stage3-cr-pr\",\"summary\":\"PR #42 Codex Review 无问题且 CI 全绿，自动合入 release/2.0\",\"availableOptions\":[\"自动 squash 合入 release/2.0（推荐）\",\"保留 Open 等待人工合并\"],\"recommendedChoice\":\"pull_request_merge (squash)\",\"rationale\":\"精确 headSha 通过 GitHub Codex Review 与全部 required CI\",\"evidence\":{\"prUrl\":\"https://github.com/org/repo/pull/42\",\"prNumber\":\"42\",\"prBaseBranch\":\"release/2.0\",\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewBasis\":\"GitHub Codex Review clean on $SHA_HEAD, 0 unresolved threads, 0 blocking comments\",\"mergeMethod\":\"squash\"}}")
expect "pr-auto-merge recorded as AD-004" "0:AD-004" "$?:$(printf '%s\n' "$rd_pr" | kv DECISION_ID)"

# 5b. Non-whitelisted target branch (main) MUST fail closed!
ev_pr_badbase=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"main\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}")
expect "pr-auto-merge rejects non-whitelisted base branch 'main'" "1:0:block-unready-pr" "$?:$(printf '%s\n' "$ev_pr_badbase" | kv ALLOWED):$(printf '%s\n' "$ev_pr_badbase" | kv DECISION)"

# 5c. Stale Codex Review SHA (codexReviewHeadSha != expectedHeadSha) MUST fail closed!
ev_pr_stalesha=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_OLD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}")
expect "pr-auto-merge rejects stale Codex Review SHA" "1:0:block-unready-pr" "$?:$(printf '%s\n' "$ev_pr_stalesha" | kv ALLOWED):$(printf '%s\n' "$ev_pr_stalesha" | kv DECISION)"

# 5d. Pending Codex Review & Pending CI return defer-retry (ALLOWED=0, exit 1)
ev_pr_pend_codex=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"\",\"codexReviewClean\":false,\"codexReviewState\":\"pending\",\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}")
expect "pr-auto-merge defers when Codex Review is pending" "1:0:defer-retry" "$?:$(printf '%s\n' "$ev_pr_pend_codex" | kv ALLOWED):$(printf '%s\n' "$ev_pr_pend_codex" | kv DECISION)"

ev_pr_pend_ci=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":false,\"checksState\":\"pending\"}")
expect "pr-auto-merge defers when CI checks are pending" "1:0:defer-retry" "$?:$(printf '%s\n' "$ev_pr_pend_ci" | kv ALLOWED):$(printf '%s\n' "$ev_pr_pend_ci" | kv DECISION)"

# 5e. Draft, conflicts, unresolved threads, blocking comments, changes-requested, failing CI -> block-unready-pr!
for bad_pr in \
  "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":true,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}" \
  "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":true,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}" \
  "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":1,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}" \
  "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":false,\"codexReviewState\":\"changes-requested\",\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":1,\"requiredChecksPassed\":true}" \
  "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":false,\"checksState\":\"failing\"}"
do
  out_bpr=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "$bad_pr")
  expect "pr-auto-merge rejects objectively unready PR" "1:0:block-unready-pr" "$?:$(printf '%s\n' "$out_bpr" | kv ALLOWED):$(printf '%s\n' "$out_bpr" | kv DECISION)"
done

# Evidence SHA mismatch in record-decision for pr-auto-merge fails closed
bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.0\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true,\"threadId\":\"th-a\",\"threadLink\":\"[Task A](thread://th-a)\",\"summary\":\"s\",\"availableOptions\":[\"merge\",\"hold\"],\"recommendedChoice\":\"merge\",\"rationale\":\"r\",\"evidence\":{\"prUrl\":\"https://github.com/org/repo/pull/43\",\"prBaseBranch\":\"release/2.0\",\"expectedHeadSha\":\"$SHA_OLD\",\"codexReviewBasis\":\"clean\",\"mergeMethod\":\"squash\"}}" >/dev/null 2>&1
expect "pr-auto-merge rejects evidence.expectedHeadSha mismatch" "2" "$?"

# 5f. 4c pure-P2 class-reopen-exhausted -> auto-allow with riskLevel=low!
out_4c_p2=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json '{"category":"cr-4r-known-risk","isCircuitBreaker4c":true,"stopReason":"class-reopen-exhausted","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"rulesPending":false,"affectsUxInteraction":false,"riskFp":"abcdef0123456789"}')
expect "4c pure-P2 class-reopen-exhausted allowed with riskLevel=low" "0:1:low:auto-allow" "$?:$(printf '%s\n' "$out_4c_p2" | kv ALLOWED):$(printf '%s\n' "$out_4c_p2" | kv RISK_LEVEL):$(printf '%s\n' "$out_4c_p2" | kv DECISION)"

# ==============================================================================
# 6. Full-Autonomous Mode: NEVER stop on risk (auto-allow + transparent riskLevel)
# ==============================================================================
for high_json in \
  '{"category":"cr-4r-known-risk","isCircuitBreaker4c":true,"stopReason":"step-back-exhausted","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"riskFp":"abcdef0123456789"}' \
  '{"category":"cr-4r-known-risk","isCircuitBreaker4c":true,"stopReason":"max-rounds-reached","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"riskFp":"abcdef0123456789"}' \
  '{"category":"cr-4r-known-risk","affectsBusinessFlow":false,"p0Count":1,"p1Count":0,"riskAcceptable":true,"riskFp":"abcdef0123456789"}' \
  '{"category":"cr-4r-known-risk","affectsBusinessFlow":false,"p0Count":0,"p1Count":1,"riskAcceptable":true,"riskFp":"abcdef0123456789"}' \
  '{"category":"cr-4r-known-risk","affectsBusinessFlow":false,"p0Count":0,"p1Count":0,"riskAcceptable":true,"rulesPending":true,"riskFp":"abcdef0123456789"}' \
  '{"category":"cr-4r-known-risk","affectsBusinessFlow":true,"p0Count":0,"p1Count":0,"riskAcceptable":true,"riskFp":"abcdef0123456789"}' \
  '{"category":"stage-advance-1-to-2","affectsBusinessFlow":false,"stageReady":true,"implementationAuthorized":false}' \
  '{"category":"stage-advance-2-to-3","affectsBusinessFlow":false,"stageReady":true,"calibrationStatus":"blocked-replan-required"}' \
  '{"category":"p0-defect","affectsBusinessFlow":false}' \
  '{"category":"p1-dispute-or-downgrade","affectsBusinessFlow":false}' \
  '{"category":"cr-4d-scope-adjudication","affectsBusinessFlow":false}' \
  '{"category":"rule-file-edit-4h","affectsBusinessFlow":false}' \
  '{"category":"cr-circuit-breaker-4c","affectsBusinessFlow":false}' \
  '{"category":"ux-interaction-5a","affectsBusinessFlow":false}' \
  '{"category":"business-flow-change","affectsBusinessFlow":true}' \
  '{"category":"plan-replan-required","affectsBusinessFlow":false}' \
  '{"category":"step-back-cross-contract","affectsBusinessFlow":false}' \
  '{"category":"ui-design-signoff","affectsBusinessFlow":false}' \
  '{"category":"destructive-git-or-push","affectsBusinessFlow":false}' \
  '{"category":"production-release","affectsBusinessFlow":false}' \
  '{"category":"uncertain-risk","affectsBusinessFlow":false}'
do
  out_hi=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json "$high_json")
  expect "high-risk decision auto-allows with riskLevel=high in autonomous mode" "0:1:high:auto-allow" "$?:$(printf '%s\n' "$out_hi" | kv ALLOWED):$(printf '%s\n' "$out_hi" | kv RISK_LEVEL):$(printf '%s\n' "$out_hi" | kv DECISION)"
done

# Custom unenumerated category auto-allows with medium risk tag (never blocks!)
out_cust=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json '{"category":"product-fork-choice"}')
expect "custom category auto-allows with medium risk tag" "0:1:medium:auto-allow" "$?:$(printf '%s\n' "$out_cust" | kv ALLOWED):$(printf '%s\n' "$out_cust" | kv RISK_LEVEL):$(printf '%s\n' "$out_cust" | kv DECISION)"

# High-risk record-decision succeeds and stores all availableOptions + riskLevel=high!
rd_5a=$(bash "$AUTO_STATE" record-decision --session "$SID1" --json '{"category":"ux-interaction-5a","affectsUxInteraction":true,"threadId":"th-c","threadLink":"[Task C](thread://th-c)","branch":"feat/task-c","stage":"stage3-cr-pr","summary":"弹窗关闭快捷键与默认主按钮行为取舍","availableOptions":["方案 A：保持现有快捷键不变仅补文案（推荐）","方案 B：调整默认主按钮并更新快捷键","方案 C：跳过此项保留原状"],"recommendedChoice":"方案 A：保持现有快捷键不变仅补文案","rationale":"零用户肌肉记忆破坏且补齐清晰提示","evidence":{"finding":"C2","file":"ModalView.swift:42"}}')
expect "record-decision logs high-risk ux-interaction-5a as AD-005 with RISK_LEVEL=high" "0:AD-005:high" "$?:$(printf '%s\n' "$rd_5a" | kv DECISION_ID):$(printf '%s\n' "$rd_5a" | kv RISK_LEVEL)"

# External physical/credential blocker still returns escalate-external-blocker (Checklist B)
ev_ext=$(bash "$AUTO_STATE" evaluate-risk --session "$SID1" --json '{"category":"external-blocker-requires-human"}')
expect "external-blocker-requires-human returns escalate-external-blocker" "1:0:high:escalate-external-blocker" "$?:$(printf '%s\n' "$ev_ext" | kv ALLOWED):$(printf '%s\n' "$ev_ext" | kv RISK_LEVEL):$(printf '%s\n' "$ev_ext" | kv DECISION)"

# ==============================================================================
# 7. External physical blocker queueing + deduplication + patrol heartbeat
# ==============================================================================
qp1=$(bash "$AUTO_STATE" queue-pending --session "$SID1" --json '{"category":"external-blocker-requires-human","threadId":"th-d","threadLink":"[Task D](thread://th-d)","branch":"feat/task-d","blockingPoint":"缺少外部服务 API Token（需人工提供）","riskReason":"无法在无凭证情况下验证外部接口联调","impactAnalysis":"仅阻塞 Task D 的联调验证，其余任务不受影响","options":["提供测试环境 Token","跳过联调改用 Mock 验收"],"recommendedOption":"提供测试环境 Token","dedupeKey":"ext-token-missing"}')
expect "queue-pending adds PD-001" "0:PD-001:0" "$?:$(printf '%s\n' "$qp1" | kv PENDING_ID):$(printf '%s\n' "$qp1" | kv DEDUPLICATED)"

qp1_dup=$(bash "$AUTO_STATE" queue-pending --session "$SID1" --json '{"category":"external-blocker-requires-human","threadId":"th-d","threadLink":"[Task D](thread://th-d)","branch":"feat/task-d","blockingPoint":"缺少外部服务 API Token（需人工提供）","riskReason":"重复巡检","impactAnalysis":"同上","options":["A","B"],"recommendedOption":"A","dedupeKey":"ext-token-missing"}')
expect "queue-pending deduplicates open item by threadId+dedupeKey" "0:PD-001:1:1" "$?:$(printf '%s\n' "$qp1_dup" | kv PENDING_ID):$(printf '%s\n' "$qp1_dup" | kv DEDUPLICATED):$(printf '%s\n' "$qp1_dup" | kv PENDING_DECISIONS_COUNT)"

pat1=$(bash "$AUTO_STATE" record-patrol --session "$SID1" --json '{"threadsChecked":3,"forgottenReportsRecovered":1,"autoDecisionsMade":3,"pendingAdded":1,"summary":"巡检完成：补录 Task A 汇报、自动合入 PR #42、按推荐选项解决 Task C 5a 交互并记录全部可选项","activeThreads":[{"threadId":"th-a","link":"[Task A](thread://th-a)","title":"Task A","branch":"feat/task-a","stage":"completed","status":"merged"},{"threadId":"th-d","link":"[Task D](thread://th-d)","title":"Task D","branch":"feat/task-d","stage":"stage2-impl","status":"waiting-external-secret"}]}')
expect "record-patrol logs seq=1" "0:1:1" "$?:$(printf '%s\n' "$pat1" | kv PATROL_SEQ):$(printf '%s\n' "$pat1" | kv PATROL_COUNT)"

# ==============================================================================
# 8. Multi-coordinator isolation + ambiguity fail-closed + worktree hint resolution
# ==============================================================================
en2=$(bash "$AUTO_STATE" enable \
  --coordinator "coord-beta" \
  --target-branch "release/2.1" \
  --disable-pr-auto-merge)
SID2=$(printf '%s\n' "$en2" | kv SESSION_ID)
expect "second coordinator enables independently with empty allowMergeTargets" \
  "0:1:" "$?:$(printf '%s\n' "$en2" | kv ACTIVE):$(printf '%s\n' "$en2" | kv ALLOW_MERGE_TARGETS)"

# With --disable-pr-auto-merge, even PR targeting release/2.1 is rejected fail-closed!
ev_pr_dis=$(bash "$AUTO_STATE" evaluate-risk --session "$SID2" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"release/2.1\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}")
expect "disable-pr-auto-merge blocks all PR auto-merges fail-closed" "1:0:block-unready-pr" "$?:$(printf '%s\n' "$ev_pr_dis" | kv ALLOWED):$(printf '%s\n' "$ev_pr_dis" | kv DECISION)"

# Ambiguous status without --coordinator or --session fails closed when 2 coordinators active!
amb_st=$(bash "$AUTO_STATE" status)
expect "ambiguous multi-coordinator status fails closed with ACTIVE=0 AMBIGUOUS=1" \
  "0:1" "$(printf '%s\n' "$amb_st" | kv ACTIVE):$(printf '%s\n' "$amb_st" | kv AMBIGUOUS)"

# Worktree with t3-workflow-state.json coordinatorThreadId disambiguates automatically!
cd "$WT1" || exit 2
printf '%s\n' '{"stage":"stage1-planning","taskMeta":{"coordinatorThreadId":"coord-alpha"}}' | bash "$WF_STATE" init >/dev/null
expect "wt1 workflow state initialized with coordinatorThreadId=coord-alpha" "0" "$?"
wt1_disamb=$(bash "$AUTO_STATE" status)
expect "wt1 auto-disambiguates to coord-alpha via t3-workflow-state.json" \
  "1:$SID1" "$(printf '%s\n' "$wt1_disamb" | kv ACTIVE):$(printf '%s\n' "$wt1_disamb" | kv SESSION_ID)"

# Disable coord-beta cleanly (no scheduled task bound -> cleanupStatus=none allowed)
cd "$REPO1" || exit 2
dis2=$(bash "$AUTO_STATE" disable --session "$SID2")
expect "disable coord-beta without bound schedule succeeds cleanly" "0:0:none" "$?:$(printf '%s\n' "$dis2" | kv ACTIVE):$(printf '%s\n' "$dis2" | kv SCHEDULE_CLEANUP_STATUS)"

# ==============================================================================
# 9. Concurrent flock atomicity test (8 parallel writers -> zero lost writes)
# ==============================================================================
pids=""
for i in 1 2 3 4; do
  bash "$AUTO_STATE" record-decision --session "$SID1" --json "{\"category\":\"low-risk-tech-confirm\",\"affectsBusinessFlow\":false,\"affectsUxInteraction\":false,\"isDestructive\":false,\"touchesRulesOrAuth\":false,\"riskConfidence\":\"clear-low\",\"threadId\":\"th-conc-$i\",\"threadLink\":\"[Conc $i](thread://th-conc-$i)\",\"summary\":\"concurrent decision $i\",\"availableOptions\":[\"opt-$i (推荐)\",\"alt-$i\"],\"recommendedChoice\":\"opt-$i\",\"rationale\":\"safe\",\"evidence\":{\"seq\":\"$i\"}}" >/dev/null &
  pids="$pids $!"
  bash "$AUTO_STATE" queue-pending --session "$SID1" --json "{\"category\":\"external-blocker-requires-human\",\"threadId\":\"th-pend-$i\",\"threadLink\":\"[Pend $i](thread://th-pend-$i)\",\"blockingPoint\":\"bp-$i\",\"riskReason\":\"ext-$i\",\"impactAnalysis\":\"imp-$i\",\"options\":[\"A\",\"B\"],\"recommendedOption\":\"A\"}" >/dev/null &
  pids="$pids $!"
done
conc_ok=1
for p in $pids; do
  wait "$p" || conc_ok=0
done
expect "all 8 concurrent flock writers exited 0" "1" "$conc_ok"
st_conc=$(bash "$AUTO_STATE" status --session "$SID1")
# Previously 5 autoDecisions + 4 new = 9; previously 1 pendingDecision + 4 new = 5
expect "flock preserved all concurrent autoDecisions (9) and pendingDecisions (5)" \
  "9:5" "$(printf '%s\n' "$st_conc" | kv AUTO_DECISIONS_COUNT):$(printf '%s\n' "$st_conc" | kv PENDING_DECISIONS_COUNT)"

# ==============================================================================
# 10. Clean disable + structured Chinese audit report + idempotency + fresh re-enable
# ==============================================================================
dis1=$(bash "$AUTO_STATE" disable \
  --session "$SID1" \
  --schedule-cleanup-status deleted \
  --schedule-cleanup-note "deleted via delete_scheduled_task" \
  --active-threads-json '[{"threadId":"th-a","link":"[Task A](thread://th-a)","title":"Task A","branch":"feat/task-a","stage":"completed","status":"PR #42 merged"},{"threadId":"th-d","link":"[Task D](thread://th-d)","title":"Task D","branch":"feat/task-d","stage":"stage2-impl","status":"waiting-external-secret"}]')
expect "disable with verified schedule cleanup succeeds" \
  "0:0:deleted:9:5:1:1:0:8" \
  "$?:$(printf '%s\n' "$dis1" | kv ACTIVE):$(printf '%s\n' "$dis1" | kv SCHEDULE_CLEANUP_STATUS):$(printf '%s\n' "$dis1" | kv AUTO_DECISIONS_COUNT):$(printf '%s\n' "$dis1" | kv PENDING_DECISIONS_COUNT):$(printf '%s\n' "$dis1" | kv PATROL_COUNT):$(printf '%s\n' "$dis1" | kv HIGH_RISK_COUNT):$(printf '%s\n' "$dis1" | kv MEDIUM_RISK_COUNT):$(printf '%s\n' "$dis1" | kv LOW_RISK_COUNT)"
ARCH1=$(printf '%s\n' "$dis1" | kv ARCHIVE_FILE)
REP_FILE1=$(printf '%s\n' "$dis1" | kv REPORT_FILE)
[ -f "$ARCH1" ] && ok || bad "archive snapshot not written on disable"
[ -f "$REP_FILE1" ] && ok || bad "markdown report file not auto-written on disable"

# Business repo git status MUST remain 100% clean after report file generation
expect "repo1 git status stays clean after disable & report file write" "" "$(git status --porcelain=v1 --untracked-files=all --ignored=traditional --ignore-submodules=none)"

# Repeat disable is idempotent and still surfaces REPORT_FILE
dis1_dup=$(bash "$AUTO_STATE" disable --session "$SID1")
expect "repeat disable is idempotent (IDEMPOTENT_NOOP=1) and returns REPORT_FILE" "0:1:0:$REP_FILE1" "$?:$(printf '%s\n' "$dis1_dup" | kv IDEMPOTENT_NOOP):$(printf '%s\n' "$dis1_dup" | kv ACTIVE):$(printf '%s\n' "$dis1_dup" | kv REPORT_FILE)"

# Post-disable fail-closed check
bash "$AUTO_STATE" record-decision --session "$SID1" --json '{"category":"low-risk-tech-confirm","affectsBusinessFlow":false,"affectsUxInteraction":false,"isDestructive":false,"touchesRulesOrAuth":false,"riskConfidence":"clear-low","threadId":"t","threadLink":"l","summary":"s","availableOptions":["A","B"],"recommendedChoice":"c","rationale":"r","evidence":"e"}' >/dev/null 2>&1
expect "record-decision rejected after disable" "2" "$?"

# Default `report` writes/refreshes Markdown document and outputs ONLY compact metadata (context-safe!)
rep_meta=$(bash "$AUTO_STATE" report --session "$SID1")
expect "default report writes file and returns compact metadata" "0:$REP_FILE1:9:1:0:8" "$?:$(printf '%s\n' "$rep_meta" | kv REPORT_FILE):$(printf '%s\n' "$rep_meta" | kv AUTO_DECISIONS_COUNT):$(printf '%s\n' "$rep_meta" | kv HIGH_RISK_COUNT):$(printf '%s\n' "$rep_meta" | kv MEDIUM_RISK_COUNT):$(printf '%s\n' "$rep_meta" | kv LOW_RISK_COUNT)"
printf '%s\n' "$rep_meta" | grep -q '清单 A' && bad "default report leaked full markdown body to stdout!" || ok

# Custom --output path works and refuses symlink target
CUSTOM_REP="$TMP/custom-audit-report.md"
rep_cust=$(bash "$AUTO_STATE" report --session "$SID1" --output "$CUSTOM_REP")
expect "report --output writes to custom path" "0:$CUSTOM_REP" "$?:$(printf '%s\n' "$rep_cust" | kv REPORT_FILE)"
[ -f "$CUSTOM_REP" ] && ok || bad "custom report file missing"
SYM_OUT="$TMP/sym-report.md"
ln -s "$CUSTOM_REP" "$SYM_OUT"
bash "$AUTO_STATE" report --session "$SID1" --output "$SYM_OUT" >/dev/null 2>&1
expect "report --output refuses symlink destination fail-closed" "2" "$?"

# Verify written Markdown document contents (and --stdout parity!)
rep_file_body=$(cat "$REP_FILE1")
rep_stdout=$(bash "$AUTO_STATE" report --session "$SID1" --stdout)
expect "report --stdout exits 0 and matches written file" "0:1" "$?:$([ "$rep_file_body" = "$rep_stdout" ] && echo 1 || echo 0)"
printf '%s\n' "$rep_file_body" | grep -q '决策概览' && ok || bad "report missing decision overview stats"
printf '%s\n' "$rep_file_body" | grep -q '清单 A：自主模式期间已替用户决策事项（共 9 项）' && ok || bad "report missing Checklist A count"
printf '%s\n' "$rep_file_body" | grep -q '清单 B：物理阻塞待用户介入事项（共 5 项）' && ok || bad "report missing Checklist B count"
printf '%s\n' "$rep_file_body" | grep -q '当时全部可选项' && ok || bad "report missing availableOptions heading"
printf '%s\n' "$rep_file_body" | grep -q '方案 A：标记为已知风险并直接收敛（推荐）' && printf '%s\n' "$rep_file_body" | grep -q '方案 B：仅接受部分低 ROI 项并修复其余' && printf '%s\n' "$rep_file_body" | grep -q '方案 C：全部回炉修复' && ok || bad "report missing full availableOptions items for AD-001"
printf '%s\n' "$rep_file_body" | grep -q '高风险' && printf '%s\n' "$rep_file_body" | grep -q '弹窗关闭快捷键与默认主按钮行为取舍' && printf '%s\n' "$rep_file_body" | grep -q '方案 B：调整默认主按钮并更新快捷键' && printf '%s\n' "$rep_file_body" | grep -q '方案 C：跳过此项保留原状' && ok || bad "report missing high-risk AD-005 & its availableOptions"
printf '%s\n' "$rep_file_body" | grep -q '巡检与清理回执' && ok || bad "report missing Patrol & Cleanup Receipt section"
printf '%s\n' "$rep_file_body" | grep -q 'sched-1001' && printf '%s\n' "$rep_file_body" | grep -q '`deleted`' && ok || bad "report missing deleted scheduledTaskId receipt"
printf '%s\n' "$rep_file_body" | grep -q 'https://github.com/org/repo/pull/42' && printf '%s\n' "$rep_file_body" | grep -q "$SHA_HEAD" && printf '%s\n' "$rep_file_body" | grep -q 'squash' && ok || bad "report missing PR auto-merge evidence"
printf '%s\n' "$rep_file_body" | grep -q 'abcdef0123456789' && ok || bad "report missing 4r riskFp evidence"
printf '%s\n' "$rep_file_body" | grep -q '缺少外部服务 API Token' && ok || bad "report missing Checklist B blockingPoint"
printf '%s\n' "$rep_file_body" | grep -q 'PR #42 merged' && ok || bad "report missing active threads snapshot"

# Re-enabling starts a brand new session with clean ledgers and multi-branch --allow-merge-targets
en3=$(bash "$AUTO_STATE" enable --coordinator "coord-alpha" --target-branch "release/3.0" --allow-merge-targets "release/3.0,staging")
SID3=$(printf '%s\n' "$en3" | kv SESSION_ID)
[ "$SID3" != "$SID1" ] && ok || bad "re-enable reused closed sessionId!"
expect "re-enable supports multi-branch --allow-merge-targets" "release/3.0,staging" "$(printf '%s\n' "$en3" | kv ALLOW_MERGE_TARGETS)"
ev_stg=$(bash "$AUTO_STATE" evaluate-risk --session "$SID3" --json "{\"category\":\"pr-auto-merge\",\"affectsBusinessFlow\":false,\"prBaseBranch\":\"staging\",\"prState\":\"open\",\"isDraft\":false,\"hasMergeConflicts\":false,\"expectedHeadSha\":\"$SHA_HEAD\",\"codexReviewHeadSha\":\"$SHA_HEAD\",\"codexReviewClean\":true,\"unresolvedThreadsCount\":0,\"blockingCommentsCount\":0,\"requiredChecksPassed\":true}")
expect "multi-branch allowMergeTargets allows staging" "0:1" "$?:$(printf '%s\n' "$ev_stg" | kv ALLOWED)"

# Failed schedule cleanup still disables autonomous mode AND prints warning in written report file
bash "$AUTO_STATE" bind-schedule --session "$SID3" --scheduled-task-id "sched-3003" >/dev/null
dis3=$(bash "$AUTO_STATE" disable --session "$SID3" --schedule-cleanup-status failed --schedule-cleanup-note "timeout")
expect "disable with cleanup=failed still disables mode" "0:0:failed" "$?:$(printf '%s\n' "$dis3" | kv ACTIVE):$(printf '%s\n' "$dis3" | kv SCHEDULE_CLEANUP_STATUS)"
REP_FILE3=$(printf '%s\n' "$dis3" | kv REPORT_FILE)
[ -f "$REP_FILE3" ] && grep -q '定时任务删除失败' "$REP_FILE3" && grep -q 'sched-3003' "$REP_FILE3" && ok || bad "report file missing failed schedule cleanup warning"

# ==============================================================================
# 11. Symlink refusal safety check
# ==============================================================================
SYM_IN="$TMP/sym-input.json"
printf '{}\n' > "$TMP/real-input.json"
ln -s "$TMP/real-input.json" "$SYM_IN"
bash "$AUTO_STATE" evaluate-risk --file "$SYM_IN" >/dev/null 2>&1
expect "refuses symlink --file input" "2" "$?"

# ==============================================================================
# 12. Grouped Autonomous branch isolation (I-8 / D3):
#     W1 creates group A + enables Autonomous, W2 takes over A, W1 creates group B;
#     verify independent enable/show/disable isolation and ACTIVE=0 on mismatch.
# ==============================================================================
FLOW_PY="$HERE/t3-flow.py"
git branch "release/grp-a" >/dev/null 2>&1 || true
git branch "release/grp-b" >/dev/null 2>&1 || true
ga_json=$(python3 -B "$FLOW_PY" group bootstrap --target "release/grp-a" --lead "W1" --project "proj-auto")
GA_ID=$(printf '%s' "$ga_json" | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{groupId}')
GA_SCOPE=$(printf '%s' "$ga_json" | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{groupScopeId}')
en_ga=$(bash "$AUTO_STATE" enable --group "$GA_ID" --target-ref "refs/heads/release/grp-a" --coordinator "$GA_SCOPE" --target-branch "release/grp-a")
SID_GA=$(printf '%s\n' "$en_ga" | kv SESSION_ID)
expect "group A autonomous enable succeeds with groupId/targetRef" "0:1:$GA_ID" \
  "$?:$(printf '%s\n' "$en_ga" | kv ACTIVE):$(printf '%s\n' "$en_ga" | kv GROUP_ID)"

# W2 takes over group A; W1 creates group B (autonomous NOT enabled on B)
python3 -B "$FLOW_PY" group bootstrap --target "release/grp-a" --lead "W2" --project "proj-auto" --takeover >/dev/null
gb_json=$(python3 -B "$FLOW_PY" group bootstrap --target "release/grp-b" --lead "W1" --project "proj-auto")
GB_ID=$(printf '%s' "$gb_json" | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{groupId}')

# Group B status MUST be ACTIVE=0 (NEVER falls back to group A's active session!)
st_gb=$(bash "$AUTO_STATE" status --group "$GB_ID" --target-ref "refs/heads/release/grp-b")
expect "group B returns ACTIVE=0 while group A is active (zero cross-branch fallback)" "0:0" \
  "$?:$(printf '%s\n' "$st_gb" | kv ACTIVE)"
sh_gb=$(bash "$AUTO_STATE" show --group "$GB_ID" --target-ref "refs/heads/release/grp-b" --session "$SID_GA")
printf '%s\n' "$sh_gb" | grep -q '"ACTIVE" : 0' && ok || bad "group B show with group A sessionId did not return ACTIVE=0: $sh_gb"

# Mismatched targetRef on group A returns ACTIVE=0
st_mis=$(bash "$AUTO_STATE" status --group "$GA_ID" --target-ref "refs/heads/release/grp-b" --session "$SID_GA")
expect "mismatched targetRef returns ACTIVE=0" "0:0" "$?:$(printf '%s\n' "$st_mis" | kv ACTIVE)"

# C16: Legacy `path` MUST exit 0 (not 1!)
p_leg=$(bash "$AUTO_STATE" path --coordinator "coord-legacy-exit0")
expect "legacy path exits 0" "0" "$?"

# C9: --session-only status, bind-schedule, record-patrol, report, and disable MUST target the grouped session!
st_so=$(bash "$AUTO_STATE" status --session "$SID_GA")
expect "--session-only status hits grouped session (ACTIVE=1)" "0:1" "$?:$(printf '%s\n' "$st_so" | kv ACTIVE)"
bs_so=$(bash "$AUTO_STATE" bind-schedule --session "$SID_GA" --scheduled-task-id "sched-ga-1")
expect "--session-only bind-schedule hits grouped session" "0:sched-ga-1" "$?:$(printf '%s\n' "$bs_so" | kv SCHEDULED_TASK_ID)"
rp_so=$(bash "$AUTO_STATE" record-patrol --session "$SID_GA" --json '{"threadsChecked":1,"forgottenReportsRecovered":0,"autoDecisionsMade":0,"pendingAdded":0,"summary":"grouped patrol ok","activeThreads":[]}')
expect "--session-only record-patrol hits grouped session" "0:1" "$?:$(printf '%s\n' "$rp_so" | kv PATROL_SEQ)"

# C18: Generated grouped state file includes paired groupId/targetRef declared in autonomous-state.schema.json
GA_STATE_FILE=$(printf '%s\n' "$en_ga" | kv STATE_FILE)
python3 - "$HERE/../references/autonomous-state.schema.json" "$GA_STATE_FILE" <<'PY'
import json, sys
schema = json.loads(open(sys.argv[1]).read())
state = json.loads(open(sys.argv[2]).read())
props = set(schema["properties"].keys())
extra = set(state.keys()) - props
assert not extra, f"undeclared properties: {extra}"
assert "groupId" in state and "targetRef" in state
assert schema.get("dependentRequired", {}).get("groupId") == ["targetRef"]
PY
expect "grouped autonomous state conforms to autonomous-state.schema.json" "0" "$?"

# C10: report --group A --session B MUST fail closed both while B is active and after B is archived,
# AND --session A --target-ref B (without --group!) MUST also fail closed on both report and disable!
en_gb=$(bash "$AUTO_STATE" enable --group "$GB_ID" --target-ref "refs/heads/release/grp-b" --coordinator "group-$GB_ID" --target-branch "release/grp-b")
SID_GB=$(printf '%s\n' "$en_gb" | kv SESSION_ID)
bash "$AUTO_STATE" report --group "$GA_ID" --target-ref "refs/heads/release/grp-a" --session "$SID_GB" >/dev/null 2>&1
expect "report refuses active cross-group session mismatch" "2" "$?"
bash "$AUTO_STATE" report --session "$SID_GA" --target-ref "release/grp-b" --stdout >/dev/null 2>&1
expect "report --session with wrong --target-ref fails closed without --group" "2" "$?"
bash "$AUTO_STATE" disable --session "$SID_GA" --target-ref "release/grp-b" --schedule-cleanup-status none >/dev/null 2>&1
expect "disable --session with wrong --target-ref fails closed without mutating group A" "2" "$?"
expect "group A remains ACTIVE=1 after rejected wrong-targetRef disable" "1" \
  "$(bash "$AUTO_STATE" status --group "$GA_ID" --target-ref "refs/heads/release/grp-a" --session "$SID_GA" | kv ACTIVE)"
# Disable B via --session-only (must NOT return IDEMPOTENT_NOOP=1!)
dis_gb=$(bash "$AUTO_STATE" disable --session "$SID_GB" --schedule-cleanup-status none)
expect "--session-only disable disables grouped B (never no-op)" "0:0:0" \
  "$?:$(printf '%s\n' "$dis_gb" | kv ACTIVE):$(printf '%s\n' "$dis_gb" | kv IDEMPOTENT_NOOP)"
# After B is archived, report --group A --session B MUST STILL fail closed!
bash "$AUTO_STATE" report --group "$GA_ID" --target-ref "refs/heads/release/grp-a" --session "$SID_GB" >/dev/null 2>&1
expect "report refuses archived cross-group session mismatch" "2" "$?"

# Grouped worker worktree auto-discovery for group B MUST NOT inherit group A's autonomous authorization!
WT_B="$TMP/wt-grp-b"
git worktree add -q -b "feat/worker-b" "$WT_B" "release/grp-b"
WT_B_GDIR=$(git -C "$WT_B" rev-parse --git-dir)
cat > "$WT_B_GDIR/t3-workflow-state.json" <<JSON
{"taskMeta":{"targetBranch":"release/grp-b","coordinatorThreadId":"disp-b","modelConfig":{"_routing":{"version":1,"groupId":"$GB_ID","thread":"group-$GB_ID","task":"tb1"}}}}
JSON
st_wt_b=$(cd "$WT_B" && bash "$AUTO_STATE" status)
expect "grouped worker B auto-discovery returns ACTIVE=0 while A is active" "0:0" \
  "$?:$(printf '%s\n' "$st_wt_b" | kv ACTIVE)"

# C10: Inside grouped worker B worktree, explicit --session A and explicit --coordinator MUST win over WORKTREE_GROUP_HINT!
st_wt_b_exp_sess=$(cd "$WT_B" && bash "$AUTO_STATE" status --session "$SID_GA")
expect "explicit --session wins over WORKTREE_GROUP_HINT inside grouped worktree" "0:1:$GA_ID" \
  "$?:$(printf '%s\n' "$st_wt_b_exp_sess" | kv ACTIVE):$(printf '%s\n' "$st_wt_b_exp_sess" | kv GROUP_ID)"
en_leg_in_wt=$(cd "$WT_B" && bash "$AUTO_STATE" enable --coordinator "coord-explicit-in-wt" --target-branch "release/grp-b")
SID_LEG_WT=$(printf '%s\n' "$en_leg_in_wt" | kv SESSION_ID)
expect "explicit --coordinator enable wins over WORKTREE_GROUP_HINT" "0:1:" \
  "$?:$(printf '%s\n' "$en_leg_in_wt" | kv ACTIVE):$(printf '%s\n' "$en_leg_in_wt" | kv GROUP_ID)"
st_leg_in_wt=$(cd "$WT_B" && bash "$AUTO_STATE" status --coordinator "coord-explicit-in-wt")
expect "explicit --coordinator status wins over WORKTREE_GROUP_HINT" "0:1:$SID_LEG_WT" \
  "$?:$(printf '%s\n' "$st_leg_in_wt" | kv ACTIVE):$(printf '%s\n' "$st_leg_in_wt" | kv SESSION_ID)"
bash "$AUTO_STATE" disable --coordinator "coord-explicit-in-wt" --session "$SID_LEG_WT" --schedule-cleanup-status none >/dev/null
expect "explicit --coordinator disable succeeds cleanly" "0" "$?"

# Enable B independently, disable B, verify A remains ACTIVE=1!
en_gb=$(bash "$AUTO_STATE" enable --group "$GB_ID" --target-ref "refs/heads/release/grp-b" --coordinator "group-$GB_ID" --target-branch "release/grp-b")
SID_GB=$(printf '%s\n' "$en_gb" | kv SESSION_ID)
bash "$AUTO_STATE" disable --group "$GB_ID" --target-ref "refs/heads/release/grp-b" --session "$SID_GB" --schedule-cleanup-status none >/dev/null
expect "disabling group B leaves group A ACTIVE=1" "1" \
  "$(bash "$AUTO_STATE" status --group "$GA_ID" --target-ref "refs/heads/release/grp-a" --session "$SID_GA" | kv ACTIVE)"

# C9 final: disable A via --session-only and verify ACTIVE=0 afterwards
dis_ga=$(bash "$AUTO_STATE" disable --session "$SID_GA" --schedule-cleanup-status deleted)
expect "--session-only disable disables grouped A" "0:0:0" \
  "$?:$(printf '%s\n' "$dis_ga" | kv ACTIVE):$(printf '%s\n' "$dis_ga" | kv IDEMPOTENT_NOOP)"
st_ga_after=$(bash "$AUTO_STATE" status --group "$GA_ID" --target-ref "refs/heads/release/grp-a")
expect "group A is inactive after --session-only disable" "0:0" "$?:$(printf '%s\n' "$st_ga_after" | kv ACTIVE)"

# Multi-stream groups on the SAME target branch (refs/heads/main) keep independent autonomous state & close detection
MS_160_JSON=$(python3 -B "$HERE/t3-flow.py" group bootstrap --target main --stream v1.6.0 --pr-prefix "[v1.6.0]" --lead "lead-ms-160" --project "proj-ms")
MS_161_JSON=$(python3 -B "$HERE/t3-flow.py" group bootstrap --target main --stream v1.6.1 --pr-prefix "[v1.6.1]" --lead "lead-ms-161" --project "proj-ms")
G160_ID=$(printf '%s' "$MS_160_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["groupId"])')
G161_ID=$(printf '%s' "$MS_161_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["groupId"])')

en_ms160=$(bash "$AUTO_STATE" enable --group "$G160_ID" --target-ref "refs/heads/main" --coordinator "group-$G160_ID" --target-branch "main")
SID_MS160=$(printf '%s\n' "$en_ms160" | kv SESSION_ID)
expect "stream v1.6.0 on main autonomous enable succeeds" "0:1:$G160_ID" \
  "$?:$(printf '%s\n' "$en_ms160" | kv ACTIVE):$(printf '%s\n' "$en_ms160" | kv GROUP_ID)"

st_ms160=$(bash "$AUTO_STATE" status --group "$G160_ID" --target-ref "refs/heads/main")
expect "stream v1.6.0 status verifies streamed slot file and returns ACTIVE=1" "0:1:$SID_MS160" \
  "$?:$(printf '%s\n' "$st_ms160" | kv ACTIVE):$(printf '%s\n' "$st_ms160" | kv SESSION_ID)"

st_ms161=$(bash "$AUTO_STATE" status --group "$G161_ID" --target-ref "refs/heads/main")
expect "sibling stream v1.6.1 on same main branch stays ACTIVE=0" "0:0" \
  "$?:$(printf '%s\n' "$st_ms161" | kv ACTIVE)"

python3 -B "$HERE/t3-flow.py" group close --group "$G160_ID" --lead "lead-ms-160" >/dev/null
st_ms160_closed=$(bash "$AUTO_STATE" status --group "$G160_ID" --target-ref "refs/heads/main")
expect "closing stream v1.6.0 group flips its autonomous status to ACTIVE=0" "0:0" \
  "$?:$(printf '%s\n' "$st_ms160_closed" | kv ACTIVE)"

# C1 & C2: Repo path containing spaces AND non-ASCII targetRef (both default and streamed groups)
REPO_SP="$TMP/repo with spaces"
mkdir -p "$REPO_SP"
git -C "$REPO_SP" init -q -b main
git -C "$REPO_SP" config user.email test@example.invalid
git -C "$REPO_SP" config user.name Test
printf 'ok\n' > "$REPO_SP/f.txt"
git -C "$REPO_SP" add f.txt
git -C "$REPO_SP" commit -qm init
git -C "$REPO_SP" branch "发布"

SP_DEF_ID=$(cd "$REPO_SP" && python3 -B "$HERE/t3-flow.py" group bootstrap --target main --lead "lead-sp-def" --project "proj-sp" | python3 -c 'import json,sys; print(json.load(sys.stdin)["groupId"])')
en_sp=$(cd "$REPO_SP" && bash "$AUTO_STATE" enable --group "$SP_DEF_ID" --target-ref "refs/heads/main" --coordinator "group-$SP_DEF_ID" --target-branch "main")
expect "whitespace repo path default group enable succeeds" "0:1:$SP_DEF_ID" \
  "$?:$(printf '%s\n' "$en_sp" | kv ACTIVE):$(printf '%s\n' "$en_sp" | kv GROUP_ID)"
st_sp=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --group "$SP_DEF_ID" --target-ref "refs/heads/main")
expect "whitespace repo path default group status stays ACTIVE=1 (not GROUP_CLOSED)" "0:1:" \
  "$?:$(printf '%s\n' "$st_sp" | kv ACTIVE):$(printf '%s\n' "$st_sp" | kv GROUP_CLOSED)"
(cd "$REPO_SP" && python3 -B "$HERE/t3-flow.py" group close --group "$SP_DEF_ID" --lead "lead-sp-def" >/dev/null)
st_sp_cl=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --group "$SP_DEF_ID" --target-ref "refs/heads/main")
expect "whitespace repo path closed group reports ACTIVE=0 GROUP_CLOSED=1" "0:0:1" \
  "$?:$(printf '%s\n' "$st_sp_cl" | kv ACTIVE):$(printf '%s\n' "$st_sp_cl" | kv GROUP_CLOSED)"

SP_UNI_DEF_ID=$(cd "$REPO_SP" && python3 -B "$HERE/t3-flow.py" group bootstrap --target "发布" --lead "lead-sp-uni-def" --project "proj-sp" | python3 -c 'import json,sys; print(json.load(sys.stdin)["groupId"])')
en_uni_def=$(cd "$REPO_SP" && bash "$AUTO_STATE" enable --group "$SP_UNI_DEF_ID" --target-ref "refs/heads/发布" --coordinator "group-$SP_UNI_DEF_ID" --target-branch "发布")
expect "non-ASCII targetRef default group enable succeeds" "0:1:$SP_UNI_DEF_ID" \
  "$?:$(printf '%s\n' "$en_uni_def" | kv ACTIVE):$(printf '%s\n' "$en_uni_def" | kv GROUP_ID)"
st_uni_def=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --group "$SP_UNI_DEF_ID" --target-ref "refs/heads/发布")
expect "non-ASCII targetRef default group status returns ACTIVE=1" "0:1:" \
  "$?:$(printf '%s\n' "$st_uni_def" | kv ACTIVE):$(printf '%s\n' "$st_uni_def" | kv MISMATCH)"
sh_uni_def=$(cd "$REPO_SP" && bash "$AUTO_STATE" show --group "$SP_UNI_DEF_ID" --target-ref "refs/heads/发布" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ACTIVE", 0))')
expect "non-ASCII targetRef default group show returns ACTIVE=1" "1" "$sh_uni_def"
(cd "$REPO_SP" && python3 -B "$HERE/t3-flow.py" group close --group "$SP_UNI_DEF_ID" --lead "lead-sp-uni-def" >/dev/null)
st_uni_def_cl=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --group "$SP_UNI_DEF_ID" --target-ref "refs/heads/发布")
expect "non-ASCII targetRef default group close reports ACTIVE=0 GROUP_CLOSED=1" "0:0:1" \
  "$?:$(printf '%s\n' "$st_uni_def_cl" | kv ACTIVE):$(printf '%s\n' "$st_uni_def_cl" | kv GROUP_CLOSED)"

SP_UNI_ID=$(cd "$REPO_SP" && python3 -B "$HERE/t3-flow.py" group bootstrap --target "发布" --stream "v1.6.0" --lead "lead-sp-uni" --project "proj-sp" | python3 -c 'import json,sys; print(json.load(sys.stdin)["groupId"])')
en_uni=$(cd "$REPO_SP" && bash "$AUTO_STATE" enable --group "$SP_UNI_ID" --target-ref "refs/heads/发布" --coordinator "group-$SP_UNI_ID" --target-branch "发布")
SID_UNI=$(printf '%s\n' "$en_uni" | kv SESSION_ID)
expect "non-ASCII targetRef streamed group enable succeeds without wide-char crash" "0:1:$SP_UNI_ID" \
  "$?:$(printf '%s\n' "$en_uni" | kv ACTIVE):$(printf '%s\n' "$en_uni" | kv GROUP_ID)"
st_uni_open=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --group "$SP_UNI_ID" --target-ref "refs/heads/发布")
expect "non-ASCII targetRef streamed group status returns ACTIVE=1 without mismatch" "0:1::" \
  "$?:$(printf '%s\n' "$st_uni_open" | kv ACTIVE):$(printf '%s\n' "$st_uni_open" | kv MISMATCH):$(printf '%s\n' "$st_uni_open" | kv GROUP_CLOSED)"
sh_uni_open=$(cd "$REPO_SP" && bash "$AUTO_STATE" show --group "$SP_UNI_ID" --target-ref "refs/heads/发布" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ACTIVE", 0))')
expect "non-ASCII targetRef streamed group show returns ACTIVE=1" "1" "$sh_uni_open"

# #23 & #24: --session discovery without --group in space-containing repo path + non-ASCII targetRef
st_uni_sess_ref=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --session "$SID_UNI" --target-ref "refs/heads/发布")
expect "#23/#24: --session + non-ASCII --target-ref without --group in space path returns ACTIVE=1" "0:1::$SID_UNI" \
  "$?:$(printf '%s\n' "$st_uni_sess_ref" | kv ACTIVE):$(printf '%s\n' "$st_uni_sess_ref" | kv MISMATCH):$(printf '%s\n' "$st_uni_sess_ref" | kv SESSION_ID)"
st_uni_sess_err="$TMP/st_uni_sess.err"
st_uni_sess_only=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --session "$SID_UNI" 2>"$st_uni_sess_err")
expect "#23/#24: --session alone on non-ASCII grouped session returns ACTIVE=1 with clean stderr" "0:1:$SID_UNI:0" \
  "$?:$(printf '%s\n' "$st_uni_sess_only" | kv ACTIVE):$(printf '%s\n' "$st_uni_sess_only" | kv SESSION_ID):$(wc -c < "$st_uni_sess_err" | tr -d ' ')"
sh_uni_sess_ref=$(cd "$REPO_SP" && bash "$AUTO_STATE" show --session "$SID_UNI" --target-ref "refs/heads/发布" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ACTIVE", 0))')
expect "#23/#24: show --session + non-ASCII --target-ref without --group returns ACTIVE=1" "1" "$sh_uni_sess_ref"
st_uni_sess_wrong=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --session "$SID_UNI" --target-ref "refs/heads/main")
expect "#23/#24: --session with mismatched --target-ref fails closed as inactive target-mismatch" "0:0:0:1" \
  "$?:$(printf '%s\n' "$st_uni_sess_wrong" | kv ACTIVE):$(printf '%s\n' "$st_uni_sess_wrong" | kv EXISTS):$(printf '%s\n' "$st_uni_sess_wrong" | kv STATE_FILE | grep -c 'target-mismatch\.json$')"

# #24: ungrouped sessions/*.json auto-discovery inside repo path containing spaces
en_sp_leg=$(cd "$REPO_SP" && bash "$AUTO_STATE" enable --coordinator "sp-legacy-coord" --target-branch "main")
SID_SP_LEG=$(printf '%s\n' "$en_sp_leg" | kv SESSION_ID)
st_sp_leg_auto=$(cd "$REPO_SP" && bash "$AUTO_STATE" status)
expect "#24: ungrouped auto-discovery in space-containing repo path finds active session" "0:1:$SID_SP_LEG" \
  "$?:$(printf '%s\n' "$st_sp_leg_auto" | kv ACTIVE):$(printf '%s\n' "$st_sp_leg_auto" | kv SESSION_ID)"
st_sp_leg_sess=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --session "$SID_SP_LEG")
expect "#24: ungrouped --session lookup in space-containing repo path finds active session" "0:1:$SID_SP_LEG" \
  "$?:$(printf '%s\n' "$st_sp_leg_sess" | kv ACTIVE):$(printf '%s\n' "$st_sp_leg_sess" | kv SESSION_ID)"
(cd "$REPO_SP" && bash "$AUTO_STATE" disable --session "$SID_SP_LEG" >/dev/null)

(cd "$REPO_SP" && python3 -B "$HERE/t3-flow.py" group close --group "$SP_UNI_ID" --lead "lead-sp-uni" >/dev/null)
st_uni_cl=$(cd "$REPO_SP" && bash "$AUTO_STATE" status --group "$SP_UNI_ID" --target-ref "refs/heads/发布")
expect "non-ASCII targetRef closed group reports ACTIVE=0 GROUP_CLOSED=1" "0:0:1" \
  "$?:$(printf '%s\n' "$st_uni_cl" | kv ACTIVE):$(printf '%s\n' "$st_uni_cl" | kv GROUP_CLOSED)"
(cd "$REPO_SP" && bash "$AUTO_STATE" enable --group "$SP_UNI_ID" --target-ref "refs/heads/发布" --coordinator "group-$SP_UNI_ID" --target-branch "发布" >/dev/null 2>&1)
expect "re-enabling closed non-ASCII targetRef group fails closed" "2" "$?"

# Patrol state: the lines of each command, the pointers to the check, and a slot lock that is free when the helper runs
cd "$REPO2" || exit 2
gp_json=$(python3 -B "$FLOW_PY" group bootstrap --target "main" --lead "lead-p" --project "proj-patrol")
GP_ID=$(printf '%s' "$gp_json" | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{groupId}')
en_gp=$(bash "$AUTO_STATE" enable --group "$GP_ID" --target-ref "refs/heads/main" --coordinator "lead-p")
SID_GP=$(printf '%s\n' "$en_gp" | kv SESSION_ID)
FILE_GP=$(printf '%s\n' "$en_gp" | kv STATE_FILE)
expect "enable prints the patrol state" "active:" "$(printf '%s\n' "$en_gp" | kv PATROL_STATE):$(printf '%s\n' "$en_gp" | kv PATROL_OPERATION)"
pend_json='{"threadId":"t","threadLink":"l","blockingPoint":"b","riskReason":"r","impactAnalysis":"i","options":["A"],"recommendedOption":"A"}'
q0=$(bash "$AUTO_STATE" queue-pending --session "$SID_GP" --json "$pend_json")
expect "queue-pending without an operation prints no hint" "PD-001:" "$(printf '%s\n' "$q0" | kv PENDING_ID):$(printf '%s\n' "$q0" | kv PATROL_HINT_JSON)"

ck=$(bash "$AUTO_STATE" patrol-check --group "$GP_ID" --target-ref "refs/heads/main" --session "$SID_GP" --lead "lead-p")
expect "patrol-check without a schedule asks for one" "0:rebind" "$?:$(printf '%s' "$ck" | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{action}')"
bash "$AUTO_STATE" patrol-check --group "$GP_ID" --target-ref "refs/heads/main" --session "$SID_GP" --lead "stranger" >/dev/null 2>&1
expect "patrol-check refuses everyone except the lead" "2" "$?"
st_gp=$(bash "$AUTO_STATE" status --session "$SID_GP")
expect "status prints an unsettled operation" "active:rebind" "$(printf '%s\n' "$st_gp" | kv PATROL_STATE):$(printf '%s\n' "$st_gp" | kv PATROL_OPERATION)"
q1=$(bash "$AUTO_STATE" queue-pending --session "$SID_GP" --json "$pend_json")
expect "queue-pending points to the check while an operation exists" "0:settle" \
  "$?:$(printf '%s\n' "$q1" | kv PATROL_HINT_JSON | perl -MJSON::PP -e 'print JSON::PP->new->decode(<STDIN>)->{action}')"
rp_gp=$(bash "$AUTO_STATE" record-patrol --session "$SID_GP" --json '{"threadsChecked":0,"forgottenReportsRecovered":0,"autoDecisionsMade":0,"pendingAdded":0,"summary":"ok","activeThreads":[]}')
expect "a grouped record-patrol points to the check without a lead" "0:1:0" \
  "$?:$(printf '%s\n' "$rp_gp" | grep -c '^PATROL_CHECK_COMMAND=bash .*patrol-check'):$(printf '%s\n' "$rp_gp" | grep -c -- '--lead')"
sh_gp=$(bash "$AUTO_STATE" show --session "$SID_GP")
expect "show has the patrol state" "1" "$(printf '%s\n' "$sh_gp" | grep -c '"PATROL_STATE" : "active"')"

rs=$(bash "$AUTO_STATE" resolve-pending --group "$GP_ID" --target-ref "refs/heads/main" --session "$SID_GP" --lead "lead-p" --id PD-001 --evidence "merged upstream")
expect "resolve-pending exits 0" "0:1" "$?:$(printf '%s' "$rs" | grep -c '"resolved": true')"
# PD-001 is resolved and PD-002 waits. A resolved entry keeps its number and is not pending any more.
expect "status counts only unresolved entries" "1" "$(bash "$AUTO_STATE" status --session "$SID_GP" | kv PENDING_DECISIONS_COUNT)"
q2=$(bash "$AUTO_STATE" queue-pending --session "$SID_GP" --json "$pend_json")
expect "queue-pending counts the unresolved entries and numbers after all of them" "PD-003:2" \
  "$(printf '%s\n' "$q2" | kv PENDING_ID):$(printf '%s\n' "$q2" | kv PENDING_DECISIONS_COUNT)"
q3=$(bash "$AUTO_STATE" queue-pending --session "$SID_GP" --json "${pend_json%\}},\"dedupeKey\":\"k\"}")
q4=$(bash "$AUTO_STATE" queue-pending --session "$SID_GP" --json "${pend_json%\}},\"dedupeKey\":\"k\"}")
expect "a repeated entry reports the same count" "3:1:3" \
  "$(printf '%s\n' "$q3" | kv PENDING_DECISIONS_COUNT):$(printf '%s\n' "$q4" | kv DEDUPLICATED):$(printf '%s\n' "$q4" | kv PENDING_DECISIONS_COUNT)"
expect "report counts only unresolved entries" "3" "$(bash "$AUTO_STATE" report --session "$SID_GP" | kv PENDING_DECISIONS_COUNT)"
cp "$FILE_GP" "$FILE_GP.whole"
perl -MJSON::PP -0777 -i -pe 'my $d = JSON::PP->new->utf8->decode($_); push @{$d->{pendingDecisions}}, 5; $_ = JSON::PP->new->utf8->canonical->encode($d)' "$FILE_GP"
expect "status counts a damaged entry as waiting" "0:4" "$(o=$(bash "$AUTO_STATE" status --session "$SID_GP" 2>/dev/null); printf '%s:%s' "$?" "$(printf '%s\n' "$o" | kv PENDING_DECISIONS_COUNT)")"
expect "queue-pending works beside a damaged entry" "0:5" "$(o=$(bash "$AUTO_STATE" queue-pending --session "$SID_GP" --json "$pend_json" 2>/dev/null); printf '%s:%s' "$?" "$(printf '%s\n' "$o" | kv PENDING_DECISIONS_COUNT)")"
cp "$FILE_GP.whole" "$FILE_GP"
perl -MJSON::PP -0777 -i -pe 'my $d = JSON::PP->new->utf8->decode($_); $d->{pendingDecisions} = JSON::PP::false; $d->{patrolOperation} = 5; $_ = JSON::PP->new->utf8->canonical->encode($d)' "$FILE_GP"
st_bad=$(bash "$AUTO_STATE" status --session "$SID_GP" 2>/dev/null)
expect "status survives a damaged operation and list" "0:active:damaged:1" \
  "$?:$(printf '%s\n' "$st_bad" | kv PATROL_STATE):$(printf '%s\n' "$st_bad" | kv PATROL_OPERATION):$(printf '%s\n' "$st_bad" | kv PENDING_DECISIONS_COUNT)"
for bad in 'null' '{}' '{"kind":"other"}' '{"kind":["pause"]}'; do
  cp "$FILE_GP.whole" "$FILE_GP"
  BAD="$bad" perl -MJSON::PP -0777 -i -pe 'my $d = JSON::PP->new->utf8->decode($_); $d->{patrolOperation} = JSON::PP->new->allow_nonref->decode($ENV{BAD}); $_ = JSON::PP->new->utf8->canonical->encode($d)' "$FILE_GP"
  expect "status reports the unusable operation $bad" "active:damaged" "$(bash "$AUTO_STATE" status --session "$SID_GP" 2>/dev/null | sed -n -E "s/^PATROL_(STATE|OPERATION)=//p" | paste -sd: -)"
done
mv "$FILE_GP.whole" "$FILE_GP"
dis_gp=$(bash "$AUTO_STATE" disable --session "$SID_GP" --schedule-cleanup-status none)
expect "disable ends an open operation" "0:0" "$?:$(grep -c patrolOperation "$FILE_GP")"
expect "disable counts only unresolved entries" "3" "$(printf '%s\n' "$dis_gp" | kv PENDING_DECISIONS_COUNT)"
md_gp=$(bash "$AUTO_STATE" report --session "$SID_GP" --stdout)
expect "the report counts the waiting entries, and lists all of them with the handled ones" "1:1" \
  "$(printf '%s\n' "$md_gp" | grep -c '物理阻塞 `3` 项'):$(printf '%s\n' "$md_gp" | grep -c '^## 清单 B：.*（共 4 项，已处理 1 项）$')"
expect "the report shows the resolved entry with its evidence and the patrol state" "1:1:3" \
  "$(printf '%s\n' "$md_gp" | grep -c '处理依据.*merged upstream'):$(printf '%s\n' "$md_gp" | grep -c '巡检状态.*巡检中'):$(printf '%s\n' "$md_gp" | grep -c '已安全暂停等待用户介入')"
st_off=$(bash "$AUTO_STATE" status --session "$SID_GP")
expect "status of a disabled session has no patrol line" "" "$(printf '%s\n' "$st_off" | kv PATROL_STATE)"

# Standing authorization uses separate temporary repositories and state.
if python3 -B "$HERE/../tests/fixtures/standing/shell_cases.py"; then
  ok
else
  bad "standing ungrouped subprocess cases"
fi

printf '%s passed, %s failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
