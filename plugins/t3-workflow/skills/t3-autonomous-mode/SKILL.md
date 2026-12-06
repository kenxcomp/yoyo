---
name: t3-autonomous-mode
description: Explicitly enable, inspect, run hourly patrols for, or disable T3 Code Autonomous / Overnight Mode ("自主模式"). Never active by default; schedules a 1-hour anti-drop patrol, auto-decides verified low-risk gates (including 4r P0/P1-free known risks, routine Stage 1->2/2->3 handoffs, and whitelisted PR auto-merges after clean GitHub Codex Review + CI), queues all high-risk or business-flow decisions safely for the user, and emits a structured Chinese audit report on disable.
---

# T3 Autonomous / Overnight Mode (`t3-autonomous-mode`)

Opt-in overnight/unattended governance mode for T3 Code branch orchestration. **NEVER enable silently or by default** — activate ONLY when the user explicitly requests enabling Autonomous Mode (e.g., "开启自主模式" / "enable autonomous mode").

> **Plugin Root & Authoritative Reference**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`AUTO_STATE="$PLUGIN_ROOT/scripts/t3-autonomous-state.sh"`). Read `<PLUGIN_ROOT>/references/autonomous-mode-protocol.md` for the full risk classification matrix, exact `schedule_task` / ACP fallback payloads, hourly patrol prompt template, PR auto-merge objective gates, and failure handling.

## Hard Safety Invariants (Fail-Closed)

1. **Zero silent activation / zero normal-mode regression**: when autonomous mode is off (`ACTIVE=0`), every workflow keeps 100% existing fail-closed manual behavior.
2. **State outside working tree**: persisted under `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<project-key>/sessions/<coord-key>.json` (per-repo `git-common-dir` + per-coordinator isolation, `flock` serialized, atomic `O_EXCL`+`rename`, zero `git status` pollution).
3. **Low-risk allowlist ONLY** (every auto-decision MUST pass `t3-autonomous-state.sh evaluate-risk` + `record-decision`):
   - `cr-4r-known-risk`: strictly `P0 == 0 && P1 == 0 && RISK_ACCEPTABLE == 1`, no pending `4h` rules, no `5a` UX change, no business-flow impact → follow the Agent's ROI recommendation (NEVER blindly `--all`: accept all low-ROI via `--all`, OR partial-accept low-ROI via `--classes <...>` + fix high-ROI `REMAINING_RISK_CLASSES=`, OR fix all high-ROI via `4b`), passing `--autonomous-session "$SESSION_ID"` to `accept-risk` whenever accepting classes.
   - `stage-advance-1-to-2`: `implementationAuthorized == true` AND `check-stage-ready --for stage2` → `READY=1`.
   - `stage-advance-2-to-3`: `planCalibration.status` is `passed` or `passed-with-notes` (NEVER `blocked-replan-required`) AND `check-stage-ready --for stage3` → `READY=1`.
   - `pr-auto-merge`: PR `base` strictly in session `allowMergeTargets` whitelist (default: bound `<TARGET_BRANCH>`; empty if none/disabled), `open`, non-draft, conflict-free, **GitHub Codex Review clean on exact `expectedHeadSha`**, `0` unresolved threads, `0` blocking comments, all required CI checks passed → `pull_request_merge(expectedHeadSha: ...)`. Pending Codex Review or CI → defer to next patrol (`defer-retry`).
   - `low-risk-tech-confirm`: explicitly `clear-low` technical confirmation with zero business-flow, UX, rule/auth, or destructive impact.
4. **Hard Red-Lines (NEVER auto-decide, even while active)** → pause that branch ONLY, persist full context via `t3-autonomous-state.sh queue-pending` (Checklist B), and let independent branches continue:
   - `P0` defects, `P1` disputes or `downgrade-p1`, `4h` rule-file edits (`needs-human`), `4c` circuit-breaker stops, `5a` UX interaction-logic changes, any business-flow change, `blocked-replan-required`, planning-only (`implementationAuthorized: false`) approval, `step-back` crossing branch scope / public contract, UI design sign-off, PR targeting non-whitelisted branch or with Codex substantive issues, `git push --force` / protected branch push, destructive cleanup, production release, or **any uncertain risk (fail-closed)**.

---

## Operation 1 — Enable Autonomous Mode (开启自主模式)

1. Read `<PLUGIN_ROOT>/references/autonomous-mode-protocol.md` Sections 2–3.
2. Confirm current `<COORDINATOR_THREAD_ID>`, `<TARGET_BRANCH>`, and PR auto-merge target whitelist (`--allow-merge-targets <b1,b2>` or default `<TARGET_BRANCH>`; pass `--disable-pr-auto-merge` if user excludes PR auto-merge).
3. Activate state atomically:
   ```bash
   bash "$AUTO_STATE" enable \
     --coordinator "$COORDINATOR_THREAD_ID" \
     --coordinator-link "$COORDINATOR_LINK" \
     --target-branch "$TARGET_BRANCH" \
     [--allow-merge-targets "$ALLOW_TARGETS" | --disable-pr-auto-merge] \
     --interval-ms 3600000
   ```
   Capture `SESSION_ID`, `PATROL_CLIENT_REQUEST_ID`, `ALLOW_MERGE_TARGETS`, and `ALREADY_ACTIVE`.
4. If `ALREADY_ACTIVE=0` (or `SCHEDULED_TASK_ID` is empty), create the **1-hour scheduled patrol** (`schedule: { type: "interval", everyMs: 3600000 }`, `bindToCurrentThread: true`, `enabled: true`, `clientRequestId: "$PATROL_CLIENT_REQUEST_ID"`) using `schedule_task` (or Universal ACP Fallback per `autonomous-mode-protocol.md` Section 3), then bind its returned `scheduledTaskId`:
   ```bash
   bash "$AUTO_STATE" bind-schedule --session "$SESSION_ID" --scheduled-task-id "$SCHEDULED_TASK_ID" --next-run-at "$NEXT_RUN_AT"
   ```
5. Report confirmation to the user: `SESSION_ID`, `ALLOW_MERGE_TARGETS`, `SCHEDULED_TASK_ID`, next patrol time, and summary of active safety boundaries.

---

## Operation 2 — Inspect Status (查询自主模式状态)

Run:
```bash
bash "$AUTO_STATE" status [--coordinator "$COORDINATOR_THREAD_ID"]
bash "$AUTO_STATE" report [--session "$SESSION_ID"]
```
Report current active/disabled state, bound `SCHEDULED_TASK_ID`, patrol count, Checklist A count, and Checklist B pending items.

---

## Operation 3 — Execute Hourly Patrol Tick (定时巡检)

Follow `<PLUGIN_ROOT>/references/autonomous-mode-protocol.md` Section 3 strictly:
1. Verify `bash "$AUTO_STATE" status --session "$SESSION_ID"` reports `ACTIVE=1` (if `ACTIVE=0`, immediately delete the stale `scheduledTaskId` via `delete_scheduled_task` and stop!).
2. Inspect active unsettled threads (`t3_thread_list(settled: false)` + `t3_thread_read`) and linked open PRs (`list_thread_pull_requests` / `pull_request_read(include: ["checks", "threads", "comments"])`):
   - Recover completed task cards that forgot to report back to the coordinator;
   - Check `t3_pending_request` & gate states: auto-decide ONLY verified low-risk items (`evaluate-risk` → act → `record-decision`), queue high-risk / business-flow / uncertain items (`queue-pending`) without blocking other threads;
   - Advance verified Stage 1→2 and Stage 2→3 handoffs (`READY=1`);
   - Auto-merge whitelisted open PRs whose exact `expectedHeadSha` passed GitHub Codex Review + required CI with zero unresolved threads/blocking comments (defer if Codex Review or CI is still pending; escalate to Checklist B if Codex flags substantive/business issues).
3. Log patrol heartbeat via `bash "$AUTO_STATE" record-patrol --session "$SESSION_ID" --file "$PATROL_JSON"`.

---

## Operation 4 — Disable Autonomous Mode & Output Audit Report (关闭自主模式)

1. Read active session: `bash "$AUTO_STATE" status [--coordinator "$COORDINATOR_THREAD_ID"]` → capture `SESSION_ID` and `SCHEDULED_TASK_ID` (cross-check `list_scheduled_tasks` if needed).
2. **Mandatory scheduled-task cleanup BEFORE closing**:
   - If `SCHEDULED_TASK_ID` is non-empty, call `delete_scheduled_task(scheduledTaskId: "$SCHEDULED_TASK_ID")` (or ACP fallback). Record result as `deleted`, `not-found`, or `failed` (with error note).
3. Collect current active unsettled threads snapshot (`t3_thread_list(settled: false)`) into `$THREADS_JSON`.
4. Close session atomically (`disable` fails closed if a bound `SCHEDULED_TASK_ID` has no verified cleanup status):
   ```bash
   bash "$AUTO_STATE" disable \
     --session "$SESSION_ID" \
     --schedule-cleanup-status "<deleted|not-found|failed|none>" \
     --schedule-cleanup-note "<detail>" \
     --active-threads-file "$THREADS_JSON"
   ```
5. Generate and present the full structured Chinese audit report verbatim:
   ```bash
   bash "$AUTO_STATE" report --session "$SESSION_ID"
   ```
   Confirm the report includes **清单 A（已替用户决策事项）**, **清单 B（搁置待用户统一拍板的高风险/业务流程改动事项）**, and **巡检与清理回执** (deleted `scheduledTaskId`, patrol count, and active thread statuses).
