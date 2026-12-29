# T3 Autonomous / Overnight Mode — Machine Contracts & Patrol Reference (On-Demand Only)

Read this file **ONLY** when explicitly operating `/t3-autonomous-mode`. Normal workflows never load it.

---

## 1. State Isolation & Guarantees

- **Storage (outside repo — zero `git status` / `tree-clean` impact)**:
  - **Project Group sessions (`I-8`)**: `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<project-key>/groups/<groupId>-<refDigest8>.{json,lock}` (where `<refDigest8>` is the first 8 hex chars of `sha256(targetRef)`). All grouped CLI calls (`--group`, `--target-ref`) and grouped worker auto-discovery (`taskMeta.modelConfig._routing.groupId`) strictly address this exact path with **zero cross-branch fallback** (`ACTIVE=0` when missing, disabled, or mismatched).
  - **Legacy standalone sessions**: `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<project-key>/{sessions/<coord-key>.{json,lock},archive/<session-id>.json,reports/<session-id>.md}`.
  - `<project-key>` hashes canonical `git-common-dir` (shared across main checkout + linked worktrees, isolated per repo).
  - **Disable / Execution-Permit Serialization (`I-6`, `I-16`)**: `disable` and `t3-flow.py group permit` lock the exact same `groups/<groupId>-<refDigest8>.lock` (`autonomous_session -> group`), guaranteeing zero first host call after `disable`; every `pr.merge` (including post-crash recovery after `permit_committed`) re-runs the full live PR/Codex/CI/blocking-comment technical gate via `group verify-merge`.
- **Read-only & idempotency**: `path`/`status`/`show`/`evaluate-risk`/`report --stdout` create zero files; `show --group <groupId> --target-ref <targetRef> --session <sessionId>` returns JSON with `ACTIVE: 0` on disabled/mismatched/missing grouped sessions; `report` (default) writes/refreshes `reports/<session-id>.md` (or `--output <path>`) and outputs only compact metadata (`REPORT_FILE=` + counts) to protect conversation context; repeated `enable` returns `ALREADY_ACTIVE=1`; repeated `disable` returns `IDEMPOTENT_NOOP=1`.

---

## 2. Decision Principles & `t3-autonomous-state.sh` Machine Contracts

Every autonomous action runs `evaluate-risk` first and logs `record-decision` (which re-validates under `flock`).
- **Full-Autonomous Rule (No Stopping on Risk)**: while `ACTIVE=1`, **every engineering, product, UX, design, planning, and CR decision gate** returns `ALLOWED=1, DECISION=auto-allow` with a transparent `RISK_LEVEL=low|medium|high` tag — NEVER stall a thread because of risk! Choose the **most appropriate recommended option** (never hard-code a fixed answer; respect project safety boundaries by choosing safe/non-destructive recommended options).
- **Mandatory Full-Option Recording (`availableOptions[]`)**: `record-decision` **requires** a non-empty `availableOptions` JSON string array listing **ALL options available at decision time** (in plain business language for the user-facing audit report; keep all inter-agent `group submit` commands, patrol prompts, and Dispatcher/worker messages in **English**) plus `recommendedChoice`, `rationale`, and concrete `evidence` (fail closed exit 2 if `availableOptions` is missing or empty). The closure report prints every decision's risk badge (`high` / `medium` / `low`), full option list, adopted recommendation, rationale, and verifiable evidence.

### 2A. Common Decision Categories & Machine Contracts

| `category` | Purpose | Key Input Fields & `RISK_LEVEL` Tagging | Required Action & `record-decision` Fields |
|---|---|---|---|
| `pr-auto-merge` | Auto-merge whitelisted PR after clean GitHub Codex Review + CI | **Objective technical gate (fail-closed)**: `prBaseBranch` ∈ `allowMergeTargets` (non-empty), `prState: "open"`, `isDraft: false`, `hasMergeConflicts: false`, 40–64 hex `expectedHeadSha`, `codexReviewHeadSha == expectedHeadSha`, `codexReviewClean: true`, `unresolvedThreadsCount: 0`, `blockingCommentsCount: 0`, `requiredChecksPassed: true`. | Live-verify via `pull_request_read(include: ["checks","threads","comments"])`; merge with `pull_request_merge({ number, expectedHeadSha, method })`. Log `availableOptions` + `evidence: { prUrl, prNumber, prBaseBranch, expectedHeadSha, codexReviewBasis, mergeMethod, mergedAt }`. |
| `cr-4r-known-risk` | `/t3-cr-loop` Step `4r` ROI decision (and `4c` breaker exits) | `low` when `p0Count: 0, p1Count: 0, riskAcceptable: true, affectsBusinessFlow: false` (incl. `4c` pure-P2 `class-reopen-exhausted`); `high` when elevated signals (`p1Count > 0`, `rulesPending`, `affectsUxInteraction`, other `4c` incl. `max-cycles-reached`). | Execute recommended ROI choice (`--all`, `--classes <low-roi>` + fix remaining, `4b` fix all, or `downgrade-p1 --autonomous-session` / `ack-rules --autonomous-session`). On `STOP_REASON=max-cycles-reached`, NEVER inertially restart a 3rd review cycle or call `reset --ack-split-or-redesign` — choose only from executable exits surfaced by `diagnose` (Step `4r` close when `RISK_ACCEPTABLE=1`, late-round P1 appeal when `P1_APPEAL_ELIGIBLE=1`, split PR, or human-takeover handoff; changing tier never bypasses convergence gates). Log **all** `availableOptions` + `evidence: { riskFp, headSha, acceptedClasses, fixedClasses, ledgerPath }`. |
| `stage-advance-1-to-2` / `stage-advance-2-to-3` | Stage 1→2 / 2→3 handoffs (incl. planning-only / `blocked-replan-required`) | `low` when `stageReady: true` + `implementationAuthorized: true` / `calibrationStatus` ∈ `["passed","passed-with-notes"]`; `high` when planning-only or `blocked-replan-required`. | Execute recommended handoff or replan action; log all `availableOptions` + `evidence` (`planCommitSha`/`implementedSha`, `readyFlag`/`calibrationStatus`). |
| `low-risk-tech-confirm` / any other decision category | Universal catch-all for UX `5a`, `business-flow-change`, `ui-design-signoff`, `rule-file-edit-4h`, `cr-4d-scope-adjudication`, `p1-dispute-or-downgrade`, `cr-circuit-breaker-4c`, `plan-replan-required`, `step-back-cross-contract`, `product-fork`, `general-decision`, etc. | Auto-tagged `low` / `medium` / `high` based on category & risk flags (or explicit `riskLevel` when raising/custom). **Always `ALLOWED=1` while `ACTIVE=1`.** | Execute best recommended option in plain business language; pass `--autonomous-session "$SESSION_ID"` to `t3-cr-state.sh` (`adjudicate-scope` / `accept-risk` / `downgrade-p1` / `ack-rules`) when applicable; log all `availableOptions` + `evidence`. |

- **PR non-ready branching**: if `codexReviewState: "pending"` or `checksState: "pending"` → `evaluate-risk` returns `DECISION=defer-retry` (exit 1); wait for next patrol / `watch_pull_request`. If Codex objects / CI fails / conflicts / base not in `allowMergeTargets` → returns `DECISION=block-unready-pr` (exit 1); fix the PR or leave unmerged instead of blindly merging broken code.
- **Whitelist control**: set via `enable --allow-merge-targets <b1,b2>` (defaults to `[<TARGET_BRANCH>]`; `--disable-pr-auto-merge` or empty target sets `[]`, disabling auto-merge).

### 2B. External Physical Blockers Only (`queue-pending` → Checklist B)

Checklist B (`queue-pending`) accepts two kinds of entries. The second is a refused visual waiver with `NEXT=queue-pending` (section 2C). Otherwise it is reserved **only** for `external-blocker-requires-human` — blockers that are physically impossible to resolve without human credentials/action (e.g. missing user-only login/2FA via `request_secret`, unrecoverable external infra outage). Never use `queue-pending` merely because a code/product/UX/CR decision is high-risk.

An unresolved entry keeps the hourly patrol running. When its blocker has demonstrably ended, the lead closes it in a grouped session with `bash "$AUTO_STATE" resolve-pending --group "$GROUP_ID" --target-ref "$TARGET_REF" --session "$SESSION_ID" --lead "$LEAD_THREAD_ID" --id PD-001 --evidence "<proof>"`. The same input again changes nothing. Other evidence for a resolved entry is refused.

### 2C. Visual Waivers (`visual-fidelity-waiver`)

A Worker asks for a waiver when the visual gate failed and a fix is impossible. [visual-gate.md](visual-gate.md) section 7 defines the request, the `visualWaiver` object and every refusal.

1. Run `t3-visual-gate.py waiver-show` and open both images of each finding. For an OS or framework limit open the source yourself, save it as `sourceCopy` and write one `applicability` entry for each finding.
2. Run `evaluate-risk`, then `record-decision` with the category `visual-fidelity-waiver`, the printed options and the object `visualWaiver`. The risk is always `high`. The engine stores the options of `waiver-show` itself, for an approval and for a refusal. Only a finding of the dimension `spacing` or `theme` can be approved here. Every other dimension (`proportion`, `navigation`, `clipping`, `settled`, `chrome`) is refused with `NEXT=worker-fix`, whatever its kind. A user can still approve any waiver.
3. On approval submit `task.resolve` with exactly the token and the `AD-` entry. With `NEXT=worker-fix` record the fix as an ordinary decision, because `task.resolve` needs an `AD-` entry and a refusal has none:
   - category `general-decision`, `recommendedChoice` `Fix the finding instead`, and `evidence` that names the `RW-` ID
   - `availableOptions` in words, for example `Approve the requested visual waiver (refused as RW-001)`, `Fix the finding instead` and `Ask a person to look at the screen`
   - no field with the token, the `vw-` ID or a `visualWaiver` object. The engine treats such an input as the waiver and refuses it again

   Then submit `task.resolve` with this `AD-` ID and the choice `Fix the finding instead`. With `NEXT=queue-pending` run `queue-pending` with the image paths in `evidence`, and leave the task paused.

Never ask for the approval of a waiver under another category and never submit a refused one again with other words. The fix decision of step 3 is no waiver: it approves only the fix. Refusals are listed in the report as `已拒绝的视觉豁免`, not among the adopted decisions.

---

## 3. 1-Hour Scheduled Patrol (`schedule_task` + ACP Fallback)

**The lead writes.** In a grouped session `enable`, `bind-schedule`, `record-decision`, `queue-pending`, `record-patrol` and `disable` take `--lead "$LEAD_THREAD_ID"`, the live lead of the group. A wrong lead is always refused. After the first [rotation of the lead](communication.md#rotation-of-the-lead) of a group, a missing one is refused too, also when the session is selected only by its ID. `--coordinator` stays the scope selector. A standalone session has no lead and refuses the option.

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
If a host tool of this section (the schedule tools, or a read of section 3C) is absent from native tool declarations and `T3_ACP_MCP_NODE` is set, make the same call via:
```bash
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} \
  acp-mcp-call <schedule_task|list_scheduled_tasks|delete_scheduled_task|t3_thread_read|pull_request_list|list_thread_pull_requests|pull_request_read> '<JSON>'
```
The title must contain the session ID: it is how a schedule is found again. A Project Group creates and binds its schedule through `patrol-check` (section 3C, `rebind`). A standalone session binds the returned ID immediately via `bash "$AUTO_STATE" bind-schedule --session "$SESSION_ID" --scheduled-task-id "$SCHEDULED_TASK_ID" --client-request-id "autonomous-patrol-$SESSION_ID" [--next-run-at "$NEXT_RUN_AT"]`.

### 3B. Concise Hourly Patrol Prompt Template

**Project Group mode (use when `GROUP_ID` is set — NEVER run direct `consume` or `pull_request_merge` from Main Window):**
```text
[Autonomous Mode Hourly Patrol · Project Group] GROUP_ID=<GROUP_ID> | TARGET_REF=<TARGET_REF> | SESSION_ID=<SESSION_ID> | ALLOW_MERGE_TARGETS=<ALLOW_MERGE_TARGETS>

1. Self-heal check: run `bash "<AUTO_STATE>" status --group "<GROUP_ID>" --target-ref "<TARGET_REF>" --session "<SESSION_ID>"`. If ACTIVE=0, immediately list the schedules of this project with `list_scheduled_tasks`, delete the bound SCHEDULED_TASK_ID and every schedule with <SESSION_ID> in its title via `delete_scheduled_task` (or ACP fallback) and STOP.
2. Read-only inspection via `python3 -B "<FLOW_PY>" group board --group "<GROUP_ID>" --json`, `pending-deliveries`, and linked open PRs (`list_thread_pull_requests` + `pull_request_read(include: ["checks","threads","comments"])`):
   - If the board shows `leadRotation` with the state `accepted`, first run `python3 -B "<FLOW_PY>" group lead-rotate status --group "<GROUP_ID>" --lead "<LEAD_THREAD_ID>"` and do what it returns (`references/communication.md`, section "Rotation of the lead").
   - Unblock pending group decisions (`decision.required` / CR `4d`/`4r`/`4c`/`4h`/`5a`/`downgrade-p1` / plan approvals / stage handoffs / verified whitelisted Codex-clean + CI-green PR merges) WITHOUT stopping for risk: run `evaluate-risk --group "<GROUP_ID>" --target-ref "<TARGET_REF>" --session "<SESSION_ID>"`, log `record-decision --lead "<LEAD_THREAD_ID>"` with **all `availableOptions[]`**, `recommendedChoice`, `rationale`, and `evidence`, and submit the corresponding closed group command via `t3-flow.py group submit --lead "<LEAD_THREAD_ID>"` (`authSource: "autonomous-policy"`, `autonomousSessionId: "<SESSION_ID>"`, `decisionAuditId: "<DECISION_ID>"`).
   - When `group submit` returns a live pending `outbox` (non-null), deliver its JSON-serialized string `outbox.serializedMessage` (NEVER a raw object) to `outbox.targetThreadId` via `t3_thread_send(mode: "queue", clientRequestId: outbox.deliveryClientRequestId, message: outbox.serializedMessage, freshContext: outbox.freshContext || false)`, then acknowledge via `python3 -B "<FLOW_PY>" group pending-deliveries --group "<GROUP_ID>" --ack "<OUTBOX_ID>"`. On retry or after Dispatcher rotation when `outbox` is null, recover live pending items via `python3 -B "<FLOW_PY>" group pending-deliveries --group "<GROUP_ID>" --rebind` and deliver those `serializedMessage` strings instead. The Dispatcher alone executes `group permit`, `group verify-merge`, and host mutations.
   - Reserved peer options have priority over the rule above. If the first option of a pause is `resume-after-verified-release <kind> <id>` or `resume-after-peer-fact`, follow `references/peer-inquiry.md`: `discover`, `ask --decision`, `collect`, and submit only a returned `resume.command`. Never pick a reserved option yourself. Without a `resume`, decide among the other options.
   - Finish every open peer inquiry with `python3 -B "<INQUIRY_PY>" collect --lead "<LEAD_THREAD_ID>" --group "<GROUP_ID>" --event "<EVENT_ID>"` (open ones: `status`), then run `audit --lead "<LEAD_THREAD_ID>" --group "<GROUP_ID>"`. Start an inquiry only for a blocked task.
   - Only use `queue-pending --lead "<LEAD_THREAD_ID>"` for physically unresolvable external blockers (`external-blocker-requires-human`) and for a refused visual waiver with `NEXT=queue-pending`. Follow `references/autonomous-mode-protocol.md` section 2C for every option `approve-visual-waiver vw-…`.
3. Log heartbeat: `bash "<AUTO_STATE>" record-patrol --group "<GROUP_ID>" --target-ref "<TARGET_REF>" --session "<SESSION_ID>" --lead "<LEAD_THREAD_ID>" --file <patrol.json>`.
4. Then run `bash "<AUTO_STATE>" patrol-check --group "<GROUP_ID>" --target-ref "<TARGET_REF>" --session "<SESSION_ID>" --lead "<LEAD_THREAD_ID>"` and follow its answers as `references/autonomous-mode-protocol.md` section 3C says, until the action is `active`, `busy`, `idle_paused`, `paused_elsewhere` or `wait`. Never change the schedule in any other way.
```

**Legacy standalone coordinator mode (ungrouped only):**
```text
[Autonomous Mode Hourly Patrol] SESSION_ID=<SESSION_ID> | COORDINATOR=<COORDINATOR_THREAD_ID> | ALLOW_MERGE_TARGETS=<ALLOW_MERGE_TARGETS>

1. Self-heal check: run `bash "<AUTO_STATE>" status --session "<SESSION_ID>"`. If ACTIVE=0, immediately delete bound SCHEDULED_TASK_ID via `delete_scheduled_task` (or ACP fallback) and STOP.
2. Inspect unsettled threads (`t3_thread_list(settled: false)` + `t3_thread_read`) and linked open PRs (`list_thread_pull_requests` + `pull_request_read(include: ["checks","threads","comments"])`):
   - Recover completed task cards that forgot to report back.
   - Unblock ALL pending decision gates (`t3_pending_request`, CR `4d`/`4r`/`4c`/`4h`/`5a`/`downgrade-p1`, plan forks, UI/UX choices, stage handoffs) WITHOUT stopping for risk: run `evaluate-risk`, execute the most appropriate recommended option, and log `record-decision` with **all `availableOptions[]`**, `recommendedChoice`, `rationale`, and `evidence`.
   - For bound protocol tasks consume the original run via [communication.md](communication.md) first. Only a fresh ready result or a reconciled pending handoff can advance. Preserve all autonomous decision and disclosure gates. Advance verified `READY=1` Stage 1->2 / 2->3 handoffs and merge verified whitelisted Codex-clean + CI-green PRs with exact `expectedHeadSha` (if `defer-retry`, wait; if CI/Codex failed, route fix). Only use `queue-pending` for physically unresolvable external blockers (`external-blocker-requires-human`) and for a refused visual waiver with `NEXT=queue-pending`. Follow `references/autonomous-mode-protocol.md` section 2C for every option `approve-visual-waiver vw-…`.
3. Log heartbeat: `bash "<AUTO_STATE>" record-patrol --session "<SESSION_ID>" --file <patrol.json>`.
```

### 3C. Idle Pause & Resume (`patrol-check`, Project Group only)

The schedule is paused only after a check proved five zeros: open tasks, decisions, commands, deliveries and pull requests. The session stays enabled. A schedule that runs too much costs one empty patrol, a paused one with open work is a lost wake-up. So only the current lead changes the schedule, and everything uncertain ends with an enabled one.

```bash
bash "$AUTO_STATE" patrol-check --group "$GROUP_ID" --target-ref "$TARGET_REF" --session "$SESSION_ID" --lead "$LEAD_THREAD_ID" [--file "$ANSWERS_JSON"]
```

Start without `--file`. Each answer is one JSON object. Make its `reads` and its `hostCall`, save the verbatim host answers and run `checkCommand` with `--file`:

```json
{"request": {"...": "the object `request` of the last answer, unchanged"},
 "answers": [{"tool": "list_scheduled_tasks", "args": {"scheduledTaskId": "..."}, "result": {"tasks": []}}]}
```

- Repeat every read for each new file. Observations expire after ten minutes.
- `reads` names the first page. Add each further page of `pull_request_list` and `list_thread_pull_requests` with its `cursor`, until `nextCursor` is `null`.
- Record a host error as the `result` too. After one, repeat the call or read once. If it fails again, end the turn: the open operation keeps the need visible.
- Exit code 2 is a refusal without a write. If it refuses a schedule that you just created, delete that schedule.

| `action` | Next step |
|---|---|
| `observe` | Make the `reads` and pass their answers. |
| `pause` / `resume` | Make the `hostCall` and pass its answer. Nothing is settled before that check. |
| `takeover` | Make the `hostCall`. Then read `list_scheduled_tasks` with the deleted ID and the other `reads`, and pass the answers. |
| `rebind` | Do the lookup below and pass the answer of the adoption or creation. |
| `wait` | A former lead is still in a turn. Tell the user and run the check again later. |
| `active`, `busy` | Done. Patrols run. `busy` names the open work in `counts` and `items`. |
| `idle_paused` | Done. The schedule is paused until work arrives. |
| `paused_elsewhere` | Done. Someone paused the schedule by hand. Tell the user and leave it. |

**Lookup.** List the schedules of the project with `list_scheduled_tasks`. The ones with the session ID in the title belong to this session. Delete those that are bound to another thread. Adopt one that is bound to your own thread by `schedule_task` with its `scheduledTaskId`, the current prompt and the `enabled` of the answer, or create one from section 3A with the `title` and `enabled` of the answer when there is none. This is `enabled: true`, except once after a rotation of the lead whose session was `idle_paused`. There `rebind` says `enabled: false`: the new schedule starts paused, and the next answer asks for the proof that the group is idle or resumes it. A plain takeover always ends with an enabled schedule. Delete every further one. An interrupted enable adopts its first schedule this way.

**Resume instruction.** While the schedule is paused, missing or not yet taken over, and work is open, the group commands add the key `autonomousPatrol`:

| `action` | Who | Next step |
|---|---|---|
| `resume` | Lead | Make the `hostCall`, then run `checkCommand` with `--file`: its `request` and the answer. |
| `settle` | Lead | Run `checkCommand` and follow it. Add `--lead` with your own thread ID if it is missing. |
| `notify` | Dispatcher | Send `notification` with `group notify --deliver`, at most once per turn. Never call a schedule tool. |
| `unavailable` | Lead or Dispatcher | The command itself succeeded. The lead runs `patrol-check`. The Dispatcher reports the reason to the lead. |

`queue-pending` prints the same pointer as `PATROL_HINT_JSON`, and a grouped `record-patrol` prints `PATROL_CHECK_COMMAND`. `status` and `enable` print `PATROL_STATE=active|idle_paused`, and `PATROL_OPERATION=pause|rebind` while a step is unsettled (`damaged` when the record cannot be read; `patrol-check` then says what is wrong). `show` has `PATROL_STATE`.

**Status on request.** When the user asks for the status and the enabled session is `idle_paused`, has a `PATROL_OPERATION` or has an empty `SCHEDULED_TASK_ID`, also run the check. This finds a pull request that was reopened only on the host, and an enable that stopped before its first check gets its schedule by `rebind`.

#### Stored prompts

The host stores the prompt of an existing schedule. With an older prompt a session keeps its hourly patrols and never pauses. On `ALREADY_ACTIVE=1` and on each status request send the current template of section 3B with `schedule_task` and only `scheduledTaskId` and `prompt`. A repeat is harmless, and a paused schedule stays paused. Do this only for a bound schedule. With an empty `SCHEDULED_TASK_ID` run `patrol-check` instead: its `rebind` leads to a schedule with the current template.

#### Rollback

Before you install an older version, do this for each enabled grouped session while the present version is still installed:

1. Run `patrol-check` until no `rebind`, `takeover` or `wait` is left.
2. Send one `schedule_task` with the bound `scheduledTaskId`, the previous prompt template and `enabled: true`. Go on only when the answer shows this schedule with `enabled: true`. After an error or an unclear answer send the same call again: a repeat is harmless. While none succeeds, keep the present version or disable the session.
3. Run `patrol-check` without `--file`, then pass only that successful answer with its `request`, and stop there. This ends a pause. An idle group gets `observe` with reads. Do not make them: with their answers the check would pause again.
4. Verify `PATROL_STATE=active` without a `PATROL_OPERATION`. Disable a session that nobody needs instead.

The older code ignores the added fields.

#### Accepted limit of the wake-up

The wake-up covers work that a group record or a receipt shows. A pull request exists on the host before any local record of it. It is missed only if a person continues a finished task by hand, that turn stops between opening the pull request and writing its receipt, and the lead's turn also stops between the pause call and its check. The next group command, message or status request that leads to a check finds it, like one that was reopened on the host.

---

## 4. Disable & File-Based Audit Report (Context-Safe)

1. Delete bound `SCHEDULED_TASK_ID` first, and for a Project Group also every schedule that the lookup of section 3C finds. If a takeover is not finished (`patrol-check` asks to read former leads), wait until those turns have ended. Record the result (`deleted` / `not-found` / `failed` with exact error; even on `failed`, still disable autonomous mode immediately to halt auto-decisions and surface the warning + ID).
2. For a Project Group run `t3-peer-inquiry.py audit --lead "$LEAD_THREAD_ID" --group "$GROUP_ID"` first ([peer-inquiry.md](peer-inquiry.md), section 9). It never blocks the next step.
3. Snapshot `t3_thread_list(settled: false)` to `$THREADS_JSON` and run `disable [--group "$GROUP_ID" --target-ref "$TARGET_REF" --lead "$LEAD_THREAD_ID"] --session "$SESSION_ID" --schedule-cleanup-status ... --active-threads-file "$THREADS_JSON"`. `disable` automatically writes the full Markdown audit report to `REPORT_FILE` (`.../reports/<SESSION_ID>.md`, outside the git repo) and returns compact summary counts (`AUTO_DECISIONS_COUNT`, `HIGH_RISK_COUNT`, `MEDIUM_RISK_COUNT`, `LOW_RISK_COUNT`, `PENDING_DECISIONS_COUNT`, `PATROL_COUNT`, `REPORT_FILE`).
4. **Do NOT paste the full report into chat**: reply to the user in the user's language with a concise summary + clickable Markdown link `[Full Autonomous Audit Report (<SESSION_ID>.md)](<REPORT_FILE>)` (contains Checklist A with risk tiers, full option lists, adopted recommendations and evidence + Checklist B physical blockers + patrol and cleanup receipts). Add the offline page `HTML_REPORT_FILE` as a second link, or say that it failed when `HTML_REPORT_STATUS=failed`; `disable` itself still succeeded. Use `report [--group "$GROUP_ID" --target-ref "$TARGET_REF"] --session "$SESSION_ID" [--output <path>]` to refresh a mid-run snapshot file, or `report --stdout` only for CLI/debug printing.

---

## 5. Standing Rules & Audit Panel

With a connected embedded view the user can confirm decisions and manage rules there too. It calls the same owners through the [Native UI Bridge](native-ui-bridge.md), and only the user operates it.

When `ACTIVE=0`, a user-created standing rule can approve one decision category. Its dossier, action kinds, category registry, commands, output keys, exit codes and panel API are frozen in [standing-rules.md](standing-rules.md). A match is not permission, and no standing rule covers a PR merge, destructive Git, a production release, human credentials or separate-task creation.
