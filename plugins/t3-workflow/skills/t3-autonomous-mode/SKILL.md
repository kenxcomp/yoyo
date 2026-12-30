---
name: t3-autonomous-mode
description: Explicitly enable, inspect, run hourly patrols for, or disable T3 Code Autonomous / Overnight Mode ("自主模式"). Never active by default; schedules a 1-hour anti-drop patrol, executes the most appropriate recommended option across ALL decision gates without stopping for risk (keeping objective PR readiness/whitelist checks), records ALL available options considered at decision time (`availableOptions[]`) with transparent risk tagging, and emits a structured Chinese audit report on disable. Also opens the local audit panel, where the user confirms decisions by category, copies correction prompts and manages standing auto-approve rules ("不再询问").
---

# T3 Autonomous / Overnight Mode (`t3-autonomous-mode`)

Opt-in unattended governance mode for T3 Code branch orchestration. **NEVER enable silently or by default** — activate ONLY on explicit user request (e.g. "enable autonomous mode" / "开启自主模式"). When `ACTIVE=0`, workflows ask the user, except for a decision category the user has approved in advance with a standing rule (Operation 5). **Language boundary**: all inter-agent autonomous patrol prompts, `group submit` commands, and Dispatcher/worker interactions MUST stay in **English**; only the Coordinator's user-facing summaries and audit report (`REPORT_FILE`) communicate in the user's language.

> **Plugin Root & Machine Contract Reference**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`AUTO_STATE="$PLUGIN_ROOT/scripts/t3-autonomous-state.sh"`). Read `<PLUGIN_ROOT>/references/autonomous-mode-protocol.md` for exact `evaluate-risk` / `record-decision` / `queue-pending` JSON schemas, `schedule_task` (and ACP fallback) payloads, the hourly patrol prompt template, and the idle pause with `patrol-check` (section 3C).

## Full-Autonomous Decision Rule (No Stopping on Risk + Full Option Transparency)

Never pause or stall a thread because of risk tier when `ACTIVE=1`. Every decision runs `t3-autonomous-state.sh evaluate-risk` before acting:

1. **Auto-decide EVERY decision gate with the most appropriate recommended option (NEVER stop for risk)**:
   - Separate task creation always needs a user decision. Batch confirmed out-of-scope medium/high defects by cause, including other locations, and explicitly ask whether to create or link a follow-up. Never create, send or start a separate task automatically. Keep unrelated authorized work moving.
   - Applies to **all** workflow/engineering/product/design/CR/planning gates regardless of risk level (`low | medium | high`): Step `4d` (`adjudicate-scope --autonomous-session`) / `4r` / `4c` / `4h` (`ack-rules --autonomous-session`) / `downgrade-p1 --autonomous-session` / `5a` UX interaction, business-flow choices, UI mockup sign-off, `blocked-replan-required`, Phase 2a `product_forks[]`, `4a`/`4d` scope decisions, planning-only approvals, cross-contract `step-back`, stage handoffs, and any other choice.
   - Always choose the **most appropriate recommended option** based on engineering/product ROI and project safety boundaries (never blindly pick a fixed choice — e.g. on Step `4r` choose `--all`, `--classes <low-roi>` + fix remaining, or `4b` fix all per ROI; on destructive/prod-release prompts pick the safe non-destructive / defer-release recommendation).
   - **Mandatory full-option logging (`record-decision` → Checklist A)**: every decision MUST pass **`availableOptions`** (non-empty array listing **ALL options available at decision time** in plain business language for the user-facing audit report), `recommendedChoice`, `rationale`, `riskLevel` (tagged automatically as `low | medium | high`), and concrete `evidence`. The closure report displays every decision's full option list alongside the adopted recommendation.
2. **Objective technical gates & physical blockers only (NOT risk stops)**:
   - **`pr-auto-merge`**: still checks objective merge readiness + `allowMergeTargets` whitelist (open, non-draft, conflict-free, exact `expectedHeadSha` GitHub Codex Review clean, required CI green). If Codex Review or CI is `pending` → `defer-retry` until next patrol; if failing/conflicting/Codex-objected → route a fix rather than merging broken code.
   - **Checklist B (`queue-pending`)**: reserved ONLY for physically unresolvable external blockers that cannot proceed without human credentials/action (e.g. `external-blocker-requires-human`: missing user-only login/2FA/secret). The one other entry is a refused visual waiver with `NEXT=queue-pending`.
   - **Visual waivers (`visual-fidelity-waiver`)**: `evaluate-risk` and `record-decision` check the evidence themselves and can refuse. A refusal is final for this session. With `NEXT=worker-fix` resolve the pause with a fix. Read `autonomous-mode-protocol.md` section 2C before you decide one.

3. **Peer inquiry is the one cross-coordinator action without a user trigger**: a blocked task may ask one other active coordinator ([peer-inquiry.md](../../references/peer-inquiry.md)). `t3-peer-inquiry.py` writes the `record-decision` entries of the asking and the answering side itself, so add none by hand. When the first option of a pause is `resume-after-verified-release …` or `resume-after-peer-fact`, this rule comes before rule 1: run the inquiry, submit only a returned `resume`, and never pick the reserved option as a recommendation. Cross-repo `handoff`, `launch` and `dispatch` keep their own rules.
4. **Kerrigan gets results and real blockers only**: when the user runs `$t3-kerrigan` ([kerrigan.md](../../references/kerrigan.md)), `publish` passes only the milestones `pr-opened`, `pr-merged`, `settled` and `autonomous-ended`, and a `blocker` for an item in Checklist B with the category `external-blocker-requires-human`. `filtered` is the normal answer for everything else. Never publish an `AD-xxx` decision, never reword one to pass the filter, and never wait for Kerrigan. An accepted Kerrigan request is a user request for the intake, but approves no plan or merge.

## Operations

### 1. Enable (`enable autonomous mode`)
1. **Project Group scope resolution (`I-8`)**: first check `python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" group board --lead "$CURRENT_THREAD_ID" --json` (or `--target "$TARGET_BRANCH" [--stream "$STREAM"] --json`).
   - If invoked from a background Dispatcher thread, **refuse writes** and redirect to the Main Window link (`leadLink`).
   - For a Project Group, resolve `GROUP_ID`, immutable `GROUP_SCOPE_ID`, and exact `TARGET_REF` (`refs/heads/<TARGET_BRANCH>`), and pass `--group "$GROUP_ID" --target-ref "$TARGET_REF" --coordinator "$GROUP_SCOPE_ID"` on EVERY `t3-autonomous-state.sh` call (`enable`/`status`/`show`/`bind-schedule`/`evaluate-risk`/`record-decision`/`queue-pending`/`record-patrol`/`patrol-check`/`resolve-pending`/`disable`/`report`). `patrol-check` and `resolve-pending` take `--lead "$CURRENT_THREAD_ID"` instead of `--coordinator`. The other writes (`enable`, `bind-schedule`, `record-decision`, `queue-pending`, `record-patrol`, `disable`) take `--lead "$CURRENT_THREAD_ID"` too. A wrong lead is refused, and after a rotation of the lead a missing one as well. Never pass `--lead` for a standalone session. Grouped sessions are stored independently at `<autonomous-root>/<projectKey>/groups/<groupId>-<refDigest8>.{json,lock}` with ZERO cross-branch fallback (`ACTIVE=0` on mismatch).
   - Confirm `<TARGET_BRANCH>` and PR auto-merge target whitelist (`--allow-merge-targets <b1,b2>`, default `[<TARGET_BRANCH>]`, or `--disable-pr-auto-merge`).
2. Activate state (persisted outside business repo under `~/.config/t3-workflow/autonomous/`):
   ```bash
   bash "$AUTO_STATE" enable [--group "$GROUP_ID" --target-ref "$TARGET_REF" --lead "$CURRENT_THREAD_ID"] \
     --coordinator "${GROUP_SCOPE_ID:-$COORDINATOR_THREAD_ID}" --coordinator-link "$COORDINATOR_LINK" \
     --target-branch "$TARGET_BRANCH" [--allow-merge-targets "$ALLOW_TARGETS" | --disable-pr-auto-merge] --interval-ms 3600000
   ```
3. If `ALREADY_ACTIVE=0` (or `SCHEDULED_TASK_ID` empty), register the 1-hour patrol.
   - **Project Group**: run `patrol-check`. It answers `rebind`: do the lookup of `autonomous-mode-protocol.md` section 3C, adopt or create the schedule with the **Project Group** template of section 3B, and pass that answer to the check until it says `active`. This also adopts the schedule of an interrupted enable.
   - **Standalone session**: create it via `schedule_task` (or ACP fallback per section 3) using `clientRequestId: "$PATROL_CLIENT_REQUEST_ID"`, then bind:
   ```bash
   bash "$AUTO_STATE" bind-schedule --session "$SESSION_ID" --scheduled-task-id "$SCHEDULED_TASK_ID" [--next-run-at "$NEXT_RUN_AT"]
   ```
   - On `ALREADY_ACTIVE=1` with a bound schedule of a Project Group, send the current section 3B template with `schedule_task` and only `scheduledTaskId` and `prompt`. The host keeps the old text otherwise.
4. Confirm `SESSION_ID`, `GROUP_ID`/`TARGET_REF` (if grouped), `ALLOW_MERGE_TARGETS`, `SCHEDULED_TASK_ID`, and next patrol time to the user.

### 2. Inspect Status (`inspect autonomous status`)
Run `bash "$AUTO_STATE" report [--group "$GROUP_ID" --target-ref "$TARGET_REF"] [--coordinator "$COORDINATOR_THREAD_ID" | --session "$SESSION_ID"]`. It writes/refreshes the full Markdown snapshot outside the git repo (`REPORT_FILE=<abs_path>`) and prints only compact counts. Reply to the user in the user's language with a brief status summary + clickable link `[Full Audit Report (<SESSION_ID>.md)](<REPORT_FILE>)` (**NEVER paste the full report body into chat**).

For a Project Group also read `status`. With `ACTIVE=1`:
- When `SCHEDULED_TASK_ID` is empty, `PATROL_STATE=idle_paused` or a `PATROL_OPERATION` is printed, run `patrol-check` and follow it. An empty ID is what an interrupted enable leaves, and the check binds a schedule.
- Send the current prompt template as in Operation 1 only to a bound schedule.
- With `PATROL_STATE=idle_paused` after the check, tell the user that patrols are paused because nothing is open, and that new work resumes them.

### 3. Hourly Patrol Tick (`scheduled patrol`)
1. Verify `bash "$AUTO_STATE" status [--group "$GROUP_ID" --target-ref "$TARGET_REF"] --session "$SESSION_ID"` reports `ACTIVE=1` (if `ACTIVE=0`, immediately delete the stale `SCHEDULED_TASK_ID` and every schedule of this project with the session ID in its title, and stop).
2. When the board shows `leadRotation` with the state `accepted`, start with `group lead-rotate status` (`$t3-branch-coordinator`, "Rotate the lead"). Inspect `group board` (for Project Groups) or unsettled threads (`t3_thread_list(settled: false)` + `t3_thread_read`) and linked open PRs (`pull_request_read(include: ["checks","threads","comments"])`): recover forgotten reports, unblock ALL pending decision gates by executing the most appropriate recommended option and logging `record-decision` with **all `availableOptions[]`**, submit authorized grouped actions through `t3-flow.py group submit` (`authSource: "autonomous-policy"`, `autonomousSessionId`, `decisionAuditId` — Dispatcher commits `permit_committed` under `autonomous_session -> group` and re-verifies the live `pr.merge` technical gate before every merge, `I-6`/`I-16`), and queue ONLY physically unresolvable external blockers to Checklist B. Finish open peer inquiries with `t3-peer-inquiry.py collect`, then run `t3-peer-inquiry.py audit --lead "$LEAD_THREAD_ID" --group "$GROUP_ID"`.
3. Log heartbeat: `bash "$AUTO_STATE" record-patrol [--group "$GROUP_ID" --target-ref "$TARGET_REF" --lead "$CURRENT_THREAD_ID"] --session "$SESSION_ID" --file "$PATROL_JSON"`.
4. **Project Group**: then run `patrol-check --group "$GROUP_ID" --target-ref "$TARGET_REF" --session "$SESSION_ID" --lead "$CURRENT_THREAD_ID"` and follow each answer (section 3C). With five proven zeros it pauses the schedule. The session stays enabled.
5. **Resume (`autonomousPatrol`)**: when a group command returns this key, act on it before you end the turn. On `resume` make its `hostCall`, on `settle` run its `checkCommand`, and always pass the answer back to the check. Only the current lead changes the schedule. When a Checklist B blocker has demonstrably ended, close it with `resolve-pending`, because an open entry keeps the patrols running.

### 4. Disable & Audit Report (`disable autonomous mode`)
1. Read `SESSION_ID` and `SCHEDULED_TASK_ID` via `status`.
2. **Mandatory schedule cleanup first**: delete `SCHEDULED_TASK_ID` via `delete_scheduled_task` (or ACP fallback) → record `deleted | not-found | failed`. For a Project Group also delete every schedule that the lookup of section 3C finds, and after an unfinished takeover wait first until the former leads have ended their turns.
3. For a Project Group run `python3 -B "$PLUGIN_ROOT/scripts/t3-peer-inquiry.py" audit --lead "$LEAD_THREAD_ID" --group "$GROUP_ID"`, so that finished peer inquiries get their outcome entry. A pending or failed entry never blocks `disable`: the audit panel shows the outcome later.
4. Snapshot current unsettled threads into `$THREADS_JSON` and close atomically (fails closed if a bound schedule lacks cleanup status; automatically writes the full user-facing Markdown report to `REPORT_FILE` outside the git repo and outputs compact counts):
   ```bash
   bash "$AUTO_STATE" disable [--group "$GROUP_ID" --target-ref "$TARGET_REF" --lead "$CURRENT_THREAD_ID"] --session "$SESSION_ID" \
     --schedule-cleanup-status "<deleted|not-found|failed|none>" \
     --schedule-cleanup-note "<detail>" --active-threads-file "$THREADS_JSON"
   ```
5. **Context-safe delivery (file link, NOT full paste)**: NEVER dump the full report body into chat! Reply to the user in the user's language with a concise 4–6 line summary (session ID, total decisions and high/medium/low risk counts, Checklist B physical blocker count, patrol count, and schedule cleanup receipt — prominently warning with `SCHEDULED_TASK_ID` if `failed`) plus a clickable Markdown link `[Full Autonomous Audit Report (<SESSION_ID>.md)](<REPORT_FILE>)` so the user clicks to inspect the full report (with every decision's full option list and evidence) directly in T3 Code's file viewer. Link `HTML_REPORT_FILE` next to it. When `HTML_REPORT_STATUS=failed`, say that the offline page is missing and that autonomous mode is off.
6. Then open the audit panel (Operation 5) so the user can review the decisions. `disable` never starts it.

### 5. Audit Panel & Standing Rules (`open audit panel` / `manage standing rules`)
**Embedded view first.** Run `python3 -B "$PLUGIN_ROOT/scripts/t3-native-bridge.py" capability`. Only when it prints `"mode": "embedded"`, pipe `{"version": 1, "threads": [{"threadId": "<current thread ID>", "projectId": null, "checkout": "<absolute checkout path>"}]}` once to the same script with `register-context`. Only on `registered` with an empty `skipped`, point the user to **Audit** in the embedded Yoyo view and open no panel. For every other mode or outcome, if the checkout was skipped, if the command is missing or fails, or if the user asks for the panel, do exactly what follows.

1. Open the panel in T3's Browser. Use `--rules-only` when the user only wants to manage rules:
   ```bash
   bash "$AUTO_STATE" panel [--session "$SESSION_ID" | --rules-only] [--group "$GROUP_ID" --target-ref "$TARGET_REF"] --t3-preview
   ```
   Pass the printed JSON object unchanged to `preview_open`. If T3's Browser is unavailable, pipe the same JSON via stdin to `python3 -B "$PLUGIN_ROOT/scripts/t3-autonomous-panel.py" open-external`. Never print the JSON in a report, commit or PR: it carries an access token.
2. **Only the user operates the panel and the embedded view.** Agents never click Confirm or a rule control, never call its write API and never edit `standing/rules.json`. The CLI can revoke a rule when the user asks for it, but cannot create one.
3. With `ACTIVE=0`, a rule can decide one category. Read `<PLUGIN_ROOT>/references/standing-rules.md` before using it. `STANDING_MATCH=1` from `evaluate-risk` is not permission. A `choice` receipt covers no merge, CR, stage or plan gate.
4. No rule covers a PR merge, destructive Git, a production release, human credentials, separate-task creation, or the categories `general-decision` and `uncertain-risk`. Ask the user.
5. If you hold a session enabled with `--scope`, use that session. Never call a standing command.
