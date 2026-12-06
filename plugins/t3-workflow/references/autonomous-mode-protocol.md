# T3 Autonomous / Overnight Mode — Full Protocol & Reference (On-Demand Only)

Read this reference **ONLY** when the user explicitly enables, inspects, patrols, or disables `/t3-autonomous-mode`, or when an active autonomous session triggers an eligible low-risk gate or high-risk queueing action. Normal (non-autonomous) workflows NEVER load this file.

---

## Section 1 — State Storage, Multi-Project / Multi-Coordinator Isolation & Concurrency

- **State location (outside business repository — zero `git status` / `tree-clean` impact)**:
  ```text
  ${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/
    <project-key>/                          # derived from canonical git-common-dir SHA-256 (shared across main repo + all linked worktrees)
      sessions/
        <coord-key>.json                    # per-coordinator live session state (schemaVersion 1)
        <coord-key>.lock                    # Perl Fcntl::flock(LOCK_EX) + O_NOFOLLOW lockfile
      archive/
        <session-id>.json                   # immutable archived snapshot saved on disable
  ```
- **Cross-worktree discovery**:
  - Task threads running in linked worktrees (`~/.t3/worktrees/...`) share the exact same `git-common-dir` as the coordinator checkout, so `t3-autonomous-state.sh status` automatically resolves the project.
  - If `--coordinator` is omitted, `t3-autonomous-state.sh` checks worktree-private `t3-workflow-state.json` (`taskMeta.coordinatorThreadId`) first, then resolves unambiguously if exactly 1 active session exists for the project, or fails closed (`ACTIVE=0`, `AMBIGUOUS=1`) if multiple coordinators are active simultaneously.
- **Read-only guarantee**: `path`, `status`, `show`, `evaluate-risk`, and `report` create ZERO files or directories.
- **Idempotency**:
  - Re-running `enable` while active returns `ALREADY_ACTIVE=1` and preserves the existing `SESSION_ID`, bound `SCHEDULED_TASK_ID`, and ledgers (never creates duplicate scheduled tasks or wipes history).
  - Re-running `disable` while already disabled returns `IDEMPOTENT_NOOP=1`, `ACTIVE=0`.

---

## Section 2 — Complete Risk Classification Matrix & Fail-Closed Preconditions

Every autonomous decision MUST be checked deterministically via `t3-autonomous-state.sh evaluate-risk` before acting and logged via `t3-autonomous-state.sh record-decision` (which re-runs the exact same gate under `flock`).

### 2A. Allowed Low-Risk Categories (`LOW_RISK_ALLOWLIST` ONLY)

| Category | Scope | Mandatory Machine-Checked Preconditions | Required Action & Audit Evidence |
|---|---|---|---|
| `cr-4r-known-risk` | `/t3-cr-loop` Step `4r` ROI-based decision (accept low-ROI, fix high-ROI, or both per Agent recommendation) | `p0Count == 0`, `p1Count == 0`, `riskAcceptable == true`, `rulesPending == false`, `affectsBusinessFlow == false`, `affectsUxInteraction == false`, non-empty `riskFp` | Follow the Agent's ROI recommendation — **do NOT blindly `--all`**: (A) accept all low-ROI (`accept-risk "<RISK_FP>" --all ... --autonomous-session "$SESSION_ID"`), (B) partial-accept low-ROI + fix high-ROI (`accept-risk "<RISK_FP>" --classes <low-roi> ... --autonomous-session "$SESSION_ID"`, then fix `REMAINING_RISK_CLASSES=`), or (C) fix all high-ROI (proceed to Step `4b`); log `record-decision` with `{ riskFp, headSha, acceptedClasses, fixedClasses, ledgerPath }`. |
| `stage-advance-1-to-2` | Coordinator routine Stage 1 → Stage 2 handoff (`freshContext: true`) | `stageReady == true` (`check-stage-ready --for stage2` → `READY=1`), `implementationAuthorized == true`, `affectsBusinessFlow == false` | Send Stage 2 card (`freshContext: true`) to same `<TASK_THREAD_ID>`; log `record-decision` with `{ planCommitSha, readyFlag: "READY=1", stateFile }`. |
| `stage-advance-2-to-3` | Coordinator routine Stage 2 → Stage 3 handoff (`freshContext: true`) | `stageReady == true` (`check-stage-ready --for stage3` → `READY=1`), `calibrationStatus` in `["passed", "passed-with-notes"]` (NEVER `blocked-replan-required`), `affectsBusinessFlow == false` | Send Stage 3 card (`freshContext: true`) to same `<TASK_THREAD_ID>`; log `record-decision` with `{ implementedSha, calibrationStatus, readyFlag: "READY=1" }`. |
| `pr-auto-merge` | Auto-merge open PR after clean GitHub Codex Review + required CI | `prBaseBranch` in session `allowMergeTargets` (non-empty), `prState == "open"`, `isDraft == false`, `hasMergeConflicts == false`, 40–64 hex `expectedHeadSha`, `codexReviewHeadSha == expectedHeadSha`, `codexReviewClean == true`, `unresolvedThreadsCount == 0`, `blockingCommentsCount == 0`, `requiredChecksPassed == true`, `affectsBusinessFlow == false` | Verify live via `pull_request_read(include: ["checks", "threads", "comments"])`; execute `pull_request_merge(number, expectedHeadSha, method)`; log `record-decision` with `{ prUrl, prNumber, prBaseBranch, expectedHeadSha, codexReviewBasis, mergeMethod, mergedAt }`. |
| `low-risk-tech-confirm` | Clear low-risk technical confirmation with zero behavior/contract impact | `riskConfidence == "clear-low"`, `affectsBusinessFlow == false`, `affectsUxInteraction == false`, `isDestructive == false`, `touchesRulesOrAuth == false` | Execute recommended technical choice; log `record-decision` with concrete evidence object. |

### 2B. PR Auto-Merge Objective Gate Details (`pr-auto-merge`)

1. **Whitelist enforcement**:
   - Bound at `enable` via `--allow-merge-targets <b1,b2>` (defaults to `[<TARGET_BRANCH>]` when `--target-branch` is set; `--disable-pr-auto-merge` or empty target leaves `allowMergeTargets: []`, disabling auto-merge fail-closed).
   - **NEVER** merge a PR whose base branch is not in `allowMergeTargets`. Never push protected branches directly, force-push, run destructive cleanup, or perform production releases.
2. **Exact-SHA live inspection**:
   - Call `pull_request_read(number, include: ["checks", "threads", "comments"])`.
   - Confirm: `state == "open"`, `isDraft == false`, no merge conflicts, exact `headSha`.
   - Confirm **GitHub Codex Review** completed on that **exact `headSha`** with no issues (`codexReviewHeadSha == expectedHeadSha`, `codexReviewClean == true`, `unresolvedThreadsCount == 0`, `blockingCommentsCount == 0`).
   - Confirm all required CI checks passed (`requiredChecksPassed == true`, none failing/pending).
3. **Branching on non-ready PRs**:
   - **Codex Review pending OR CI checks still running**: pass `codexReviewState: "pending"` / `checksState: "pending"` → `evaluate-risk` returns `DECISION=defer-retry` (exit 1). **Do NOT merge and do NOT spam Checklist B**; skip this round and recheck on the next 1-hour patrol (or `watch_pull_request` wakeup).
   - **Codex Review flags substantive issues / business risk OR failing CI / merge conflicts / base not in whitelist**: NEVER merge! Classify by risk — if low-risk localized bugfix within task scope, route fix back to the task thread; if high-risk / business-flow / non-whitelisted target / unresolved dispute, enqueue into Checklist B via `queue-pending` (`pr-merge-blocked-or-unlisted-target` or `business-flow-change`).
4. **Race-free merge call**:
   - Always pass exact `expectedHeadSha` to `pull_request_merge({ number, expectedHeadSha, method })` (if head moved mid-flight, GitHub/T3 rejects the merge — abort and re-verify on the new SHA).
   - Record the merge immediately via `record-decision` (`evidence` must include `prUrl`/`prNumber`, `prBaseBranch`, `expectedHeadSha`, `codexReviewBasis`, `mergeMethod`, `mergedAt`).

### 2C. Hard Red-Lines & High-Risk Queueing (Checklist B — ALWAYS Forbidden from Auto-Decision)

Any item matching the table below — OR **any uncertain / uncategorized risk (fail-closed)** — MUST NOT be auto-decided. Pause ONLY that affected thread/branch, persist full context via `t3-autonomous-state.sh queue-pending --session "$SESSION_ID" --file "$PENDING_JSON"`, and continue advancing all other independent tasks:

| High-Risk Category | Examples |
|---|---|
| `p0-defect` | Any P0 finding in `/t3-cr-loop` or testing |
| `p1-dispute-or-downgrade` | Any P1 dispute or `/t3-cr-loop` `downgrade-p1` appeal (`t3-cr-state.sh downgrade-p1` strictly forbids autonomous mode) |
| `rule-file-edit-4h` | `/t3-cr-loop` Step `4h` `needs-human` (`ack-rules` strictly forbids autonomous mode) |
| `cr-circuit-breaker-4c` | `/t3-cr-loop` Step `4c` circuit-breaker stop (`ROUND_CAP` / `MAX_ROUNDS` / `MAX_CLASS_REOPENS`) |
| `ux-interaction-5a` | `/t3-cr-loop` Step `5a` interaction-logic guard (gestures, modals/sheets, shortcuts, navigation, default actions) |
| `business-flow-change` | Any change affecting user-observable business logic, workflow semantics, or product rules |
| `plan-replan-required` | Stage 2 Calibration `blocked-replan-required` or substantive deviation from locked Plan |
| `planning-only-approval` | Stage 1 finished with `implementationAuthorized == false` awaiting human implementation sign-off |
| `step-back-cross-contract` | `step-back` refactor crossing branch scope or public API/data contract |
| `ui-design-signoff` | Step 2a dual-model UI mockup selection or visual design sign-off |
| `pr-merge-blocked-or-unlisted-target` | PR targeting a branch outside `allowMergeTargets`, merge conflict, or Codex Review substantive/business objection |
| `destructive-git-or-push` | `git push --force`, pushing protected target branch directly, `/t3-task-cleanup` destructive deletion |
| `production-release` | Production deploy, App Store release, tag/release publish |
| `uncertain-risk` | Any ambiguous or unverified risk level (**fail-closed default**) |

---

## Section 3 — 1-Hour Scheduled Patrol (`schedule_task` + Universal ACP Fallback)

### 3A. Creating the 1-Hour Patrol Schedule on `enable`

**Native MCP tool (`schedule_task`)**:
```json
{
  "title": "Autonomous Mode Hourly Patrol (<SCOPE_LABEL> / <SESSION_ID>)",
  "schedule": { "type": "interval", "everyMs": 3600000 },
  "bindToCurrentThread": true,
  "enabled": true,
  "clientRequestId": "autonomous-patrol-<SESSION_ID>",
  "prompt": "<Patrol Prompt from Section 3C>"
}
```

**Universal ACP Fallback** (when `schedule_task`, `list_scheduled_tasks`, or `delete_scheduled_task` is absent from native tool declarations and `T3_ACP_MCP_NODE` is set — **note**: some providers omit `schedule_task` from eager declarations while exposing it over ACP):
```bash
# Create 1-hour patrol
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} \
  acp-mcp-call schedule_task '<JSON_PAYLOAD>'

# List scheduled tasks (for verification)
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} \
  acp-mcp-call list_scheduled_tasks '{}'

# Delete scheduled task on disable
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} \
  acp-mcp-call delete_scheduled_task '{"scheduledTaskId":"<SCHEDULED_TASK_ID>"}'
```
If neither native tool nor `T3_ACP_MCP_NODE` is available, report clearly that automated 1-hour scheduling could not be registered (still allow manual/heartbeat checks only if user explicitly consents).

### 3B. Binding Schedule ID
Immediately after `schedule_task` returns `scheduledTaskId` (and optional `nextRunAt`), bind it:
```bash
bash "$AUTO_STATE" bind-schedule \
  --session "$SESSION_ID" \
  --scheduled-task-id "$SCHEDULED_TASK_ID" \
  --client-request-id "autonomous-patrol-$SESSION_ID" \
  [--next-run-at "$NEXT_RUN_AT"]
```

### 3C. Standard Hourly Patrol Prompt Template
Use this exact concise template as `schedule_task.prompt` (substituting `<AUTO_STATE>`, `<SESSION_ID>`, `<COORDINATOR_THREAD_ID>`, `<ALLOW_MERGE_TARGETS>`):

```text
[Autonomous Mode Hourly Patrol] SESSION_ID=<SESSION_ID> | COORDINATOR=<COORDINATOR_THREAD_ID> | ALLOW_MERGE_TARGETS=<ALLOW_MERGE_TARGETS>

1. State & self-healing check: run `bash "<AUTO_STATE>" status --session "<SESSION_ID>"`.
   - If ACTIVE=0: immediately delete bound SCHEDULED_TASK_ID via `delete_scheduled_task` (or ACP fallback) so no idle token burn occurs, and STOP.
2. Inspect active unsettled threads via `t3_thread_list(settled: false)` (and read relevant threads via `t3_thread_read`):
   a. Forgotten reports: identify task threads that finished Stage 1/2/3 or opened a PR without messaging the coordinator; ingest their state/SHA into the coordinator ledger.
   b. Pending requests & gates: check `t3_pending_request(action: "list", threadId)` and latest messages.
      - Low-risk allowlist ONLY (`cr-4r-known-risk`, `low-risk-tech-confirm`): verify via `t3-autonomous-state.sh evaluate-risk`, execute/unblock (passing `--autonomous-session <SESSION_ID>` for `accept-risk`), and log via `record-decision`.
      - High-risk / business-flow / red-lines (`P0`, `P1`/`downgrade-p1`, `4h`, `4c`, `5a`, `blocked-replan-required`, planning-only, UI sign-off, uncertain): NEVER auto-decide — enqueue via `queue-pending` (with `dedupeKey`), pause that thread safely, continue other threads.
   c. Routine stage advancement: if Stage 1 (`implementationAuthorized=true`, `READY=1`) or Stage 2 (`calibrationStatus` in `passed|passed-with-notes`, `READY=1`) is waiting idle, verify via `evaluate-risk`, send the next `freshContext: true` stage card, and log via `record-decision`.
   d. Whitelisted PR auto-merge: for each active thread's open PR (`list_thread_pull_requests` + `pull_request_read(include: ["checks","threads","comments"])`), if `base` is in `ALLOW_MERGE_TARGETS`, verify open/non-draft/conflict-free + GitHub Codex Review clean on exact `headSha` + 0 unresolved threads/blocking comments + required CI passed via `evaluate-risk`:
      - `auto-allow` -> `pull_request_merge(expectedHeadSha: <headSha>)` + `record-decision` (`pr-auto-merge` with PR URL/number, base, SHA, Codex Review basis, merge method).
      - `defer-retry` (Codex Review or CI still pending) -> skip until next patrol.
      - `escalate-high-risk` (Codex substantive/business issue, conflict, or unlisted base) -> NEVER merge; handle per risk tier / `queue-pending`.
3. Record patrol heartbeat via `bash "<AUTO_STATE>" record-patrol --session "<SESSION_ID>" --file <patrol.json>` (include counts + `activeThreads[]` snapshot).
```

---

## Section 4 — Disabling Autonomous Mode & Structured Chinese Audit Report

1. Read `SESSION_ID` and `SCHEDULED_TASK_ID` via `bash "$AUTO_STATE" status`.
2. Delete the scheduled task BEFORE disabling state (`delete_scheduled_task` or ACP fallback):
   - Success → `--schedule-cleanup-status deleted`
   - Already deleted / missing → `--schedule-cleanup-status not-found`
   - Delete call failed → `--schedule-cleanup-status failed --schedule-cleanup-note "<exact error>"` (still disables autonomous mode to halt auto-decisions immediately, and surfaces a prominent warning in the closure report with the exact `SCHEDULED_TASK_ID`).
3. Snapshot current unsettled threads via `t3_thread_list(settled: false)` into `$THREADS_JSON`.
4. Run `disable` (fail-closed if a bound `SCHEDULED_TASK_ID` lacks a cleanup status):
   ```bash
   bash "$AUTO_STATE" disable \
     --session "$SESSION_ID" \
     --schedule-cleanup-status "<deleted|not-found|failed|none>" \
     --schedule-cleanup-note "<note>" \
     --active-threads-file "$THREADS_JSON"
   ```
5. Render and present the Chinese audit report verbatim via:
   ```bash
   bash "$AUTO_STATE" report --session "$SESSION_ID"
   ```
   The report deterministically outputs:
   - **清单 A：自主模式期间已替用户决策事项**（含时间、线程 `link`、类别/阶段、问题摘要、采纳的推荐决策与理由、可验证凭证如 ledger/SHA/`RISK_FP`/PR URL + Codex Review 依据与合并方式）；
   - **清单 B：搁置待用户统一拍板的高风险 / 业务流程改动事项**（含时间、线程 `link`、风险类别与阻塞点、风险原因与影响分析、当前状态、待选方案与 Agent 推荐项）；
   - **巡检与清理回执**（已删除的定时任务 ID 与清理状态、轮询总次数、最近一次心跳摘要、当前各活跃线程状态表）。
