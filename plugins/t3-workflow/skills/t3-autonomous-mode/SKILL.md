---
name: t3-autonomous-mode
description: Explicitly enable, inspect, run hourly patrols for, or disable T3 Code Autonomous / Overnight Mode ("自主模式"). Never active by default; schedules a 1-hour anti-drop patrol, executes the Agent's recommended option on verified low-risk gates (governed by universal safety invariants + machine-checked high-leverage gates), queues all high-risk/business-flow/uncertain decisions for the user, and emits a structured Chinese audit report on disable.
---

# T3 Autonomous / Overnight Mode (`t3-autonomous-mode`)

Opt-in unattended governance mode for T3 Code branch orchestration. **NEVER enable silently or by default** — activate ONLY on explicit user request (e.g. "开启自主模式"). When `ACTIVE=0`, all workflows keep 100% existing manual fail-closed behavior.

> **Plugin Root & Machine Contract Reference**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`AUTO_STATE="$PLUGIN_ROOT/scripts/t3-autonomous-state.sh"`). Read `<PLUGIN_ROOT>/references/autonomous-mode-protocol.md` for exact `evaluate-risk` / `record-decision` / `queue-pending` JSON schemas, `schedule_task` (and ACP fallback) payloads, and the hourly patrol prompt template.

## Principle-First Decision Rule (Fail-Closed)

Never rely on ad-hoc intuition or fixed hard-coded answers. Every decision passes `t3-autonomous-state.sh evaluate-risk` before acting:

1. **Auto-decide (follow the Agent's recommended option)** — ONLY when ALL 5 universal invariants hold (`affectsBusinessFlow=false`, `affectsUxInteraction=false`, `isDestructive=false`, `touchesRulesOrAuth=false`, `riskConfidence=clear-low`), no red-line triggers, AND (for high-leverage gates: `cr-4r-known-risk`, `stage-advance-1-to-2`, `stage-advance-2-to-3`, `pr-auto-merge`) all machine preconditions pass:
   - Execute the **Agent's actual recommendation** (e.g. on Step `4r` — including `4c` stops caused solely by pure-P2 `class-reopen-exhausted` with `P0=0, P1=0, RISK_ACCEPTABLE=1` — follow ROI recommendation: `--all`, `--classes <low-roi>` + fix high-ROI, or `4b` fix all, never blindly `--all`; on `pr-auto-merge`, merge with exact `expectedHeadSha` only when whitelisted + Codex Review clean + required CI green, deferring if pending).
   - Always log verifiable evidence via `record-decision` (**Checklist A**).
2. **Escalate (NEVER auto-decide)** — if ANY red-line applies (business flow, UX interaction `5a`, UI design sign-off, `P0`, `P1` dispute/`downgrade-p1`, `4h` rules, `4c` breaker other than pure-P2 `class-reopen-exhausted` with `P0=0, P1=0, RISK_ACCEPTABLE=1`, `blocked-replan-required`, planning-only approval, cross-contract `step-back`, non-whitelisted/conflicting/Codex-objected PR, force-push/destructive cleanup/prod release) OR **risk is uncertain**:
   - Pause ONLY that affected thread, persist full context + recommended options via `queue-pending` (**Checklist B**) — writing user-facing business language (real trigger, visible UX/data/compat impact, option trade-offs; append code symbols/file:line/SHAs at the end or in reference fields so the closure report is immediately actionable) — and keep advancing independent threads.

## Operations

### 1. Enable (`开启自主模式`)
1. Confirm `<COORDINATOR_THREAD_ID>`, `<TARGET_BRANCH>`, and PR auto-merge target whitelist (`--allow-merge-targets <b1,b2>`, default `[<TARGET_BRANCH>]`, or `--disable-pr-auto-merge`).
2. Activate state (persisted outside business repo under `~/.config/t3-workflow/autonomous/`):
   ```bash
   bash "$AUTO_STATE" enable --coordinator "$COORDINATOR_THREAD_ID" --coordinator-link "$COORDINATOR_LINK" \
     --target-branch "$TARGET_BRANCH" [--allow-merge-targets "$ALLOW_TARGETS" | --disable-pr-auto-merge] --interval-ms 3600000
   ```
3. If `ALREADY_ACTIVE=0` (or `SCHEDULED_TASK_ID` empty), register the 1-hour patrol via `schedule_task` (or ACP fallback per `autonomous-mode-protocol.md` Section 3) using `clientRequestId: "$PATROL_CLIENT_REQUEST_ID"`, then bind:
   ```bash
   bash "$AUTO_STATE" bind-schedule --session "$SESSION_ID" --scheduled-task-id "$SCHEDULED_TASK_ID" [--next-run-at "$NEXT_RUN_AT"]
   ```
4. Confirm `SESSION_ID`, `ALLOW_MERGE_TARGETS`, `SCHEDULED_TASK_ID`, and next patrol time to the user.

### 2. Inspect Status (`查看自主模式状态`)
Run `bash "$AUTO_STATE" status [--coordinator "$COORDINATOR_THREAD_ID"]` and `bash "$AUTO_STATE" report [--session "$SESSION_ID"]`.

### 3. Hourly Patrol Tick (`定时巡检`)
1. Verify `bash "$AUTO_STATE" status --session "$SESSION_ID"` reports `ACTIVE=1` (if `ACTIVE=0`, immediately delete the stale `SCHEDULED_TASK_ID` and stop).
2. Inspect unsettled threads (`t3_thread_list(settled: false)` + `t3_thread_read`) and linked open PRs (`pull_request_read(include: ["checks","threads","comments"])`): recover forgotten reports, unblock verified low-risk gates per the Principle-First Rule, advance verified `READY=1` stages, merge verified whitelisted Codex-clean PRs (defer if pending), and queue high-risk/uncertain items to Checklist B.
3. Log heartbeat: `bash "$AUTO_STATE" record-patrol --session "$SESSION_ID" --file "$PATROL_JSON"`.

### 4. Disable & Audit Report (`关闭自主模式`)
1. Read `SESSION_ID` and `SCHEDULED_TASK_ID` via `status`.
2. **Mandatory schedule cleanup first**: delete `SCHEDULED_TASK_ID` via `delete_scheduled_task` (or ACP fallback) → record `deleted | not-found | failed`.
3. Snapshot current unsettled threads into `$THREADS_JSON`, close atomically (fails closed if a bound schedule lacks cleanup status), and present the Chinese audit report verbatim (**清单 A + 清单 B + 巡检与清理回执**):
   ```bash
   bash "$AUTO_STATE" disable --session "$SESSION_ID" --schedule-cleanup-status "<deleted|not-found|failed|none>" \
     --schedule-cleanup-note "<detail>" --active-threads-file "$THREADS_JSON"
   bash "$AUTO_STATE" report --session "$SESSION_ID"
   ```
