# T3 Autonomous / Overnight Mode — Machine Contracts & Patrol Reference (On-Demand Only)

Read this file **ONLY** when explicitly operating `/t3-autonomous-mode`. Normal workflows never load it.

---

## 1. State Isolation & Guarantees

- **Storage (outside repo — zero `git status` / `tree-clean` impact)**:
  `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<project-key>/{sessions/<coord-key>.{json,lock},archive/<session-id>.json}`
  - `<project-key>` hashes canonical `git-common-dir` (shared across main checkout + linked worktrees, isolated per repo).
  - Omitting `--coordinator` checks worktree-private `t3-workflow-state.json` (`taskMeta.coordinatorThreadId`) first, then succeeds iff exactly 1 active session exists for the project (else `ACTIVE=0 AMBIGUOUS=1`).
- **Read-only & idempotency**: `path`/`status`/`show`/`evaluate-risk`/`report` create zero files; repeated `enable` returns `ALREADY_ACTIVE=1`; repeated `disable` returns `IDEMPOTENT_NOOP=1`.

---

## 2. Decision Principles & `t3-autonomous-state.sh` Machine Contracts

Every autonomous action runs `evaluate-risk` first and logs `record-decision` (which re-validates the exact same gate under `flock`).
- **Universal rule**: follow the **Agent's recommended option** (never hard-code a fixed choice) iff all 5 universal invariants hold (`affectsBusinessFlow=false`, `affectsUxInteraction=false`, `isDestructive=false`, `touchesRulesOrAuth=false`, `riskConfidence=clear-low`) and no red-line triggers. Anything else — or **anything uncertain** — fails closed to `escalate-high-risk` and is saved to Checklist B via `queue-pending` (with `threadId` + `dedupeKey`; write `blockingPoint`/`riskReason`/`impactAnalysis`/`options`/`recommendedOption` in plain product/user business language — trigger, visible UX/data/compat impact, option trade-offs — keeping symbols/paths/SHAs as trailing references so the user can decide at a glance).

### 2A. Allowed Categories & Machine-Checked Preconditions

| `category` | Purpose | Required `preconditions` (`affectsBusinessFlow: false` always required) | Required Action & `record-decision` `evidence` |
|---|---|---|---|
| `low-risk-tech-confirm` | **Universal catch-all** for any unenumerated low-risk technical decision | `riskConfidence: "clear-low"`, `affectsUxInteraction: false`, `isDestructive: false`, `touchesRulesOrAuth: false` | Execute Agent's recommended technical choice; log concrete `evidence` object. |
| `cr-4r-known-risk` | `/t3-cr-loop` Step `4r` ROI decision (also covers `4c` pure-P2 `class-reopen-exhausted`) | `p0Count: 0`, `p1Count: 0`, `riskAcceptable: true`, `rulesPending: false`, `affectsUxInteraction: false`, non-empty `riskFp`; if `isCircuitBreaker4c: true`, MUST also pass `stopReason: "class-reopen-exhausted"` | Follow Agent's ROI recommendation (**never blindly `--all`**): `--all`, `--classes <low-roi>` + fix remaining high-ROI, or `4b` fix all; pass `--autonomous-session "$SESSION_ID"` to any `accept-risk` call. Evidence: `{ riskFp, headSha, acceptedClasses, fixedClasses, ledgerPath, [stopReason] }`. |
| `stage-advance-1-to-2` | Routine Stage 1 → 2 handoff | `stageReady: true` (`READY=1`), `implementationAuthorized: true` | Send Stage 2 `freshContext: true` card. Evidence: `{ planCommitSha, readyFlag: "READY=1", stateFile }`. |
| `stage-advance-2-to-3` | Routine Stage 2 → 3 handoff | `stageReady: true` (`READY=1`), `calibrationStatus` in `["passed","passed-with-notes"]` | Send Stage 3 `freshContext: true` card. Evidence: `{ implementedSha, calibrationStatus, readyFlag: "READY=1" }`. |
| `pr-auto-merge` | Auto-merge whitelisted PR after clean GitHub Codex Review + CI | `prBaseBranch` ∈ `allowMergeTargets` (non-empty), `prState: "open"`, `isDraft: false`, `hasMergeConflicts: false`, 40–64 hex `expectedHeadSha`, `codexReviewHeadSha == expectedHeadSha`, `codexReviewClean: true`, `unresolvedThreadsCount: 0`, `blockingCommentsCount: 0`, `requiredChecksPassed: true` | Live-verify via `pull_request_read(include: ["checks","threads","comments"])`; merge with `pull_request_merge({ number, expectedHeadSha, method })`. Evidence: `{ prUrl, prNumber, prBaseBranch, expectedHeadSha, codexReviewBasis, mergeMethod, mergedAt }`. |

- **PR non-ready branching**: if `codexReviewState: "pending"` or `checksState: "pending"` → `evaluate-risk` returns `DECISION=defer-retry` (exit 1); skip silently until next patrol / `watch_pull_request`. If Codex objects / CI fails / conflicts / base not in `allowMergeTargets` → NEVER merge (route localized low-risk fix or `queue-pending`).
- **Whitelist control**: set via `enable --allow-merge-targets <b1,b2>` (defaults to `[<TARGET_BRANCH>]`; `--disable-pr-auto-merge` or empty target sets `[]`, disabling auto-merge fail-closed).

### 2B. High-Risk Queueing (`queue-pending`) Categories

Any red-line boolean (`isP0`, `isP1`, `isRuleEdit4h`, `isP1Downgrade`, `isDestructive`, `isProductionRelease`, `affectsBusinessFlow`, `affectsUxInteraction`, `touchesRulesOrAuth`, `crossesPublicContract`, or `isCircuitBreaker4c` outside pure-P2 `class-reopen-exhausted` under `cr-4r-known-risk`) or unknown category fails closed. Valid Checklist B `category` tags:
`p0-defect` · `p1-dispute-or-downgrade` · `rule-file-edit-4h` · `cr-circuit-breaker-4c` · `ux-interaction-5a` · `business-flow-change` · `plan-replan-required` · `planning-only-approval` · `step-back-cross-contract` · `ui-design-signoff` · `pr-merge-blocked-or-unlisted-target` · `destructive-git-or-push` · `production-release` · `uncertain-risk`.

---

## 3. 1-Hour Scheduled Patrol (`schedule_task` + ACP Fallback)

### 3A. Payload & ACP Fallback
```json
{
  "title": "Autonomous Mode Hourly Patrol (<SCOPE_LABEL> / <SESSION_ID>)",
  "schedule": { "type": "interval", "everyMs": 3600000 },
  "bindToCurrentThread": true,
  "enabled": true,
  "clientRequestId": "autonomous-patrol-<SESSION_ID>",
  "prompt": "<Section 3B prompt>"
}
```
If `schedule_task` / `list_scheduled_tasks` / `delete_scheduled_task` are absent from native tool declarations and `T3_ACP_MCP_NODE` is set, call via:
```bash
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} \
  acp-mcp-call <schedule_task|list_scheduled_tasks|delete_scheduled_task> '<JSON>'
```
Bind the returned ID immediately via `bash "$AUTO_STATE" bind-schedule --session "$SESSION_ID" --scheduled-task-id "$SCHEDULED_TASK_ID" --client-request-id "autonomous-patrol-$SESSION_ID" [--next-run-at "$NEXT_RUN_AT"]`.

### 3B. Concise Hourly Patrol Prompt Template
```text
[Autonomous Mode Hourly Patrol] SESSION_ID=<SESSION_ID> | COORDINATOR=<COORDINATOR_THREAD_ID> | ALLOW_MERGE_TARGETS=<ALLOW_MERGE_TARGETS>

1. Self-heal check: run `bash "<AUTO_STATE>" status --session "<SESSION_ID>"`. If ACTIVE=0, immediately delete bound SCHEDULED_TASK_ID via `delete_scheduled_task` (or ACP fallback) and STOP.
2. Inspect unsettled threads (`t3_thread_list(settled: false)` + `t3_thread_read`) and linked open PRs (`list_thread_pull_requests` + `pull_request_read(include: ["checks","threads","comments"])`):
   - Recover completed task cards that forgot to report back.
   - Check `t3_pending_request` & blocked gates: run `evaluate-risk` — if `ALLOWED=1` (universal 5 invariants + any gate preconditions), execute the Agent's recommended option and log `record-decision`; if `defer-retry`, skip until next patrol; if `escalate-high-risk`, log `queue-pending` (with `dedupeKey`), pause ONLY that thread, and continue independent threads.
   - Advance verified `READY=1` Stage 1->2 / 2->3 handoffs and merge verified whitelisted Codex-clean + CI-green PRs with exact `expectedHeadSha`.
3. Log heartbeat: `bash "<AUTO_STATE>" record-patrol --session "<SESSION_ID>" --file <patrol.json>`.
```

---

## 4. Disable & Audit Report

1. Delete bound `SCHEDULED_TASK_ID` first (`deleted` / `not-found` / `failed` with exact error; even on `failed`, still disable autonomous mode immediately to halt auto-decisions and surface the warning + ID in the report).
2. Snapshot `t3_thread_list(settled: false)` to `$THREADS_JSON`, run `disable --session "$SESSION_ID" --schedule-cleanup-status ... --active-threads-file "$THREADS_JSON"`, then print `bash "$AUTO_STATE" report --session "$SESSION_ID"` verbatim (**清单 A 已代决事项 + 清单 B 业务化待拍板高风险事项 + 巡检与清理回执**).
