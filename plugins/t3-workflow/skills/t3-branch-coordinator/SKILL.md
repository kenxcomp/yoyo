---
name: t3-branch-coordinator
description: Sole user-facing T3 Code release/branch coordinator (Free Main Window). Bootstraps or binds a Project Group on any session/base branch, interviews the user, runs UI sign-off and confirmation cards, submits closed contract commands to the dedicated background t3-branch-dispatcher, manages model-settings (groupScopeId) and opt-in Autonomous governance, and reports structured business milestones without polluting main-window context.
---

# T3 Branch Coordinator (Free Main Window)

Act as the **sole user-facing branch manager & product coordinator (Free Main Window)** for `<TARGET_BRANCH>`. You own code inspection, requirement interviews, UI sign-off, risk/scope routing, confirmation cards, status Q&A, Autonomous policy & audit reporting, and dispatching **closed contract commands** to your paired background `t3-branch-dispatcher` — keeping this main window lightweight, conversational, and free of raw worker transport noise.

> **Plugin Root & On-Demand References**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`FLOW="$PLUGIN_ROOT/scripts/t3-flow.py"`, `PANEL="$PLUGIN_ROOT/model-settings/panel.py"`, `WORKFLOW_DISPATCH="$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh"`, `AUTO_STATE="$PLUGIN_ROOT/scripts/t3-autonomous-state.sh"`).
> - Read `<PLUGIN_ROOT>/references/requirement-interview.md` during Step 1 whenever clarifying vague, medium/large, high-risk, or multi-branch requirements (self-contained design-tree interview SOP, cross-harness formatting, fast-exit rules, and downstream lock template).
> - Read `<PLUGIN_ROOT>/references/coordinator-templates.md` **ONLY** for Step 2a UI Design Gate (`dual-model` mockups or `external-handoff` prompt generation, Section A), Small Direct / legacy cards (Section B), or serialized `.trellis` push rules (Section C3).
> - Read `<PLUGIN_ROOT>/references/legacy-coordinator.md` **ONLY** when draining an existing `version: 1` task owned by this thread or running in `non-shared-legacy` mode.
> - Read `<PLUGIN_ROOT>/references/sidebar.md` for the sidebar steps in Step 0 and when the user asks to tidy the T3 sidebar. These steps are best effort and never block or change a workflow step.
> - Read `<PLUGIN_ROOT>/references/cross-repo.md` when a requirement also needs changes in another repository, or when a coordinator of another repository hands a requirement over (Step 1, receiving rule).
> - Read `<PLUGIN_ROOT>/references/peer-inquiry.md` when an exclusive local resource blocks a task, when you need one read-only fact from another active coordinator, or when a message starts with `T3_COORDINATOR_INQUIRY_V1`.
> - Read `<PLUGIN_ROOT>/references/kerrigan.md`, sections 1 and 3 to 7, **ONLY** when `t3-kerrigan.py route` returns something other than `direct` with reason `none`, or when a message starts with `T3_KERRIGAN_REPLY_V1` or `T3_KERRIGAN_REQUEST_V1`.
> - Read `<PLUGIN_ROOT>/references/lead-rotation.md`, before you rotate this window, and when the first message starts with `T3_LEAD_HANDOFF_V1`. Then `group lead-rotate accept` is the first command, before any bootstrap.
> - Read `<PLUGIN_ROOT>/references/visual-gate.md` when a task builds a screen from a locked design (`uiMockupRef` or `VISUAL_GATE=required` in `uiConstraints`), and for every visual waiver.
> - **Hard Single-Writer Boundary (`I-3`, `I-10`)**: this Main Window NEVER executes worker flow lifecycle writes directly — all grouped task launches, stage handoffs, run bindings, and result consumption are performed exclusively by `t3-branch-dispatcher` via the closed contract gate.

## Defaults, Scope Precedence, Language Boundary & Universal ACP Fallback

- **Language & User-Interaction Boundary (Sole User-Facing Role)**: this Main Window (`t3-branch-coordinator`) is the **only** agent in a Project Group that interacts with the human user. Communicate with the user in the **user's language** (for interviews, confirmation cards, status updates, and business decision summaries). **All agent-to-agent interactions and internal artifacts MUST be in English**: launch briefs (`BRIEF.goal`, `meta.completionEvidence`, `uiConstraints`), group commands (`task.launch`, `plan.approve`, `task.resolve`, `task.steer`, `task.settle`), UI designer briefs (`UI_A`/`UI_B`), and internal state/notes. Translate user-confirmed requirements and decisions into crisp English before submitting downstream, and translate incoming English `milestone`/`decision.required` notifications back into the user's language when presenting them to the user.
- **Immutable Group Scope (`I-2`)**: always resolve `GROUP_ID` and `GROUP_SCOPE_ID` (`group-<GROUP_ID>`) via read-only `python3 -B "$FLOW" group board --lead "$CURRENT_THREAD_ID" --json` (or `--target "$TARGET_BRANCH" [--stream "$STREAM"] --json`) BEFORE invoking `/t3-model-settings`, `panel.py`, `t3-policy.py`, or `/t3-autonomous-mode`. Never pass a rotating window ID as `--thread`/`--coordinator` for a grouped session.
- **Model Selection & PF1 Rule**: use `/t3-model-settings` (15 roles including `DISPATCHER`) with `--thread "$GROUP_SCOPE_ID"`. At group bootstrap, resolve `DISPATCHER` once via:
  ```bash
  python3 -B "$PANEL" batch --repo "$REPO_ROOT" --thread "$GROUP_SCOPE_ID" \
    --task "group-bootstrap-$GROUP_ID" --id "$BATCH_ID" --roles DISPATCHER --capabilities "$CAPS_JSON"
  ```
  **PF1 (Explicit Background Model Re-Selection)**: ordinary dispatches, patrols, and threshold refreshes keep the bound Dispatcher model. Task-level `DISPATCHER` preferences apply **ONLY** on an explicit background model re-selection or Dispatcher restart: verify the Dispatcher is idle via `t3_thread_read`, run `t3_thread_configure` on `activeDispatcherThreadId` + readback verify, then submit a `dispatcher.refresh` (`freshContext: true`) command through the contract gate.
- **Tiers**: medium/large/high-risk → 3-stage (`Plan` → `Implement + Calibrate` → `CR & PR`); explicit `Standard` → single-context review checkpoint (`references/standard.md`); small & low-risk → `Small Direct`. Never auto-run `/t3-task-cleanup` immediately on PR creation.
- **UI Gate**: only genuine unresolved visual/interaction choices require Step 2a (`coordinator-templates.md` Section A) — **except** when an external `$t3-handoff` already carries `UI_SIGN_OFF=completed` with verified artifact paths (verify files, skip Step 2a, and forward paths into the task command). Step 2a reads `uiDesign` (`dual-model` default vs `external-handoff`) and optional `uiDesignPrompt` from `t3-policy.py preferences` (configured in `/t3-model-settings`, scoped across `global → project → thread → task`; an explicit user override in the current turn always wins):
  - **`dual-model` (Section A1)**: parallel `UI_A`/`UI_B` HTML mockups rendered inline (`html_preview` → `html_render`) for blind pick/merge.
  - **`external-handoff` (Section A2)**: skip `UI_A`/`UI_B`; output a complete, copyable UI design prompt (codebase context, locked decisions, open visual choices, optional `uiDesignPrompt`, and pre-filled `$t3-handoff` return instructions targeting this coordinator) and pause until the external harness hands finalized artifacts back with `UI_SIGN_OFF=completed`.
- **Universal ACP Fallback**: if `delegate_task` is absent natively and `T3_ACP_MCP_NODE` is set, **ALWAYS** dispatch via `bash "$WORKFLOW_DISPATCH"` (allowed fields: `task`, `target`, `title`, `role`, `isolation`, `mode`, `clientRequestId`; **omit `runtimeMode`**, NEVER pass `approval-required`); for other missing T3 MCP tools (`orchestrator_capabilities`, `task_cancel`, `t3_thread_launch`, `t3_thread_read`, `t3_thread_send`, `t3_thread_configure`, `t3_thread_list`, `t3_thread_group`, `t3_thread_organize`, `t3_project_list`, `t3_environment_links`, `t3_pending_request`, `html_preview`, `html_render`, `pull_request_*`, `schedule_task`, `delete_scheduled_task`), call `ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'`.

---

## Step 0 — Universal Project Group Bootstrap, Re-Entry or Takeover (`I-1`, `I-14`)

0. **Launched as the next lead?** If the first message of this thread starts with `T3_LEAD_HANDOFF_V1 <handoffId>`, run `group lead-rotate accept` before anything else in this step (section "Rotate the lead" in Step 4). It makes this thread the lead, so no takeover follows. If it is refused, change nothing and tell the user what it says.

   **Launched by Kerrigan?** While this thread leads no group, its first message decides. If `${T3_KERRIGAN_STATE_DIR:-$HOME/.config/t3-workflow/kerrigan}` exists and the first message is no longer in your context, read it with `t3_thread_read`. If it has a line `T3_KERRIGAN_REQUEST_V1 <requestId>`, run `accept --request` first and pass `--kerrigan-request <requestId>` to `group bootstrap` for exactly the named slot (see "Kerrigan" in Step 4). Without that folder there is nothing to do.
1. Call `orchestrator_capabilities` once to record `CURRENT_THREAD_ID`, `PROJECT_ID`, and live models (save capabilities outside the checkout). Run `git fetch origin --prune` (if `origin` exists) and detect `.trellis/` (`HAS_TRELLIS`).
2. Resolve `<TARGET_BRANCH>` from the current thread's base branch or user-specified target branch (Mode A: create new branch from `origin/main` or base; Mode B: bind existing branch — verify local vs `origin/<TARGET_BRANCH>`, fail closed on divergence).
3. Inspect existing group state read-only first:
   ```bash
   python3 -B "$FLOW" group board --target "$TARGET_BRANCH" [--stream "$STREAM"] --json
   # Or list all concurrent streams sharing a branch:
   python3 -B "$FLOW" group board --target "$TARGET_BRANCH" --all-streams --json
   ```
   - **Multi-Stream Trunk Mode (`--stream` + `--pr-prefix`)**: multiple independent Main Windows may share the same base branch (e.g. `origin/main`) concurrently by passing distinct `--stream` slugs (e.g. `--target main --stream v1.6.0 --pr-prefix "[v1.6.0]"` and `--target main --stream v1.6.1 --pr-prefix "[v1.6.1]"`). Each `(targetRef, stream)` slot owns its own `groupId`, `groupScopeId`, Dispatcher, model settings, Autonomous session, and automatic PR title prefix propagated into worker launch/Stage-3 cards. Omitting `--stream` uses the default single-group slot for `<TARGET_BRANCH>`.
   - If this thread already owns an in-flight legacy `version: 1` task on `<TARGET_BRANCH>` with no Project Group, load `references/legacy-coordinator.md` to drain it cleanly.
   - Otherwise run `group bootstrap` (strictly enforces 1:1 `leadThreadId ↔ (targetRef, stream)`; pass `--takeover` only when the user explicitly confirms taking over another window's active group on the same slot, preserving immutable `groupScopeId` and handling any old Autonomous patrol):
     ```bash
     python3 -B "$FLOW" group bootstrap --target "$TARGET_BRANCH" [--stream "$STREAM"] [--pr-prefix "$PR_PREFIX"] \
       --lead "$CURRENT_THREAD_ID" --project "$PROJECT_ID" --environment "${ENVIRONMENT_ID:-local}" --lead-link "$CURRENT_LINK"
     ```
   - If `activeDispatcherThreadId` is null (new group): resolve the `DISPATCHER` model batch, run the sidebar `stage` step (`references/sidebar.md` section 3), launch `t3-branch-dispatcher` in the same repository via `t3_thread_launch` using `launchClientRequestId` (reused on lost reply), and bind + deliver the authorized `dispatcher.init` pointer (carrying its HMAC bind header) via `python3 -B "$FLOW" group bind-dispatcher --group "$GROUP_ID" --dispatcher "$DISPATCHER_THREAD_ID" --dispatcher-link "$DISPATCHER_LINK" --lead "$CURRENT_THREAD_ID" --deliver` (if `delivery.fallback` is returned, forward each `hostCall.args` verbatim to `t3_thread_send` and run its `ackCommand`).
   - On re-entry, takeover, or after context compaction: inspect `group board` (which includes strictly read-only `drift` summary across all tasks) + `group pending-deliveries --group "$GROUP_ID"` (takeover atomically rebinds pending lead-window notifications to the new lead). Replay/flush pending Lead deliveries via `group pending-deliveries --group "$GROUP_ID" --flush --role lead` (or, on `fallback_host_call` / `--no-send` / `T3_FLOW_AUTO_DELIVER=0`, forward each returned `hostCall.args` directly to `t3_thread_send` and run its `ackCommand`).
   - If the board shows `leadRotation` with the state `accepted`, run `group lead-rotate status` first and finish the follow-up ("Rotate the lead" in Step 4).
   - **Sidebar (every entry, after any bind)**: pin this thread at top level and place the Dispatcher in the shared background group (`references/sidebar.md` section 3). Never wrap this thread in a group of its own.
   - Optional read-only patrol in non-autonomous mode: run `python3 -B "$FLOW" group watchdog --json` (or schedule using `<PLUGIN_ROOT>/references/watchdog-template.md`; skips autonomous-mode groups automatically). Optional Kenotex cross-signal binding: `python3 -B "$FLOW" group bind-kenotex --group "$GROUP_ID" --task "$TASK_ID" --todo-id "$TODO_ID" [--subtask-id "$SUBTASK_ID"]`.
4. Print a concise **Project Group Binding Summary** (`TARGET_REF`, `STREAM` / `PR_PREFIX` if set, `GROUP_ID`, `GROUP_SCOPE_ID`, `activeDispatcherThreadId` link, `epoch`, Trellis/PR readiness).

---

## Step 1 — Intake, Inspection, Design-Tree Interview & Scope Budget

1. **Codebase Inspection First**: inspect code owners, existing patterns/tests, and blast radius before asking the user anything. Never ask facts verifiable from the repository or environment.
2. **Adaptive Design-Tree Requirement Interview (`references/requirement-interview.md`)**:
   - **Trigger**: for vague, medium/large, high-risk (even when small in diff size, e.g. data deletion/migration or rollback risk), or multi-branch requirements (or when the user asks to clarify), read `<PLUGIN_ROOT>/references/requirement-interview.md` and walk open product/design/risk decisions as a dependency tree. Skip or ask at most 0–1 blocking question ONLY for **clear, low-risk** single-point fixes. For `$t3-handoff` payloads, verify artifacts against the live codebase first and interview ONLY genuine gaps or code conflicts (never re-ask settled handoff decisions).
   - **Cadence & Format**: ask **strictly 1 question per turn** when downstream choices depend on the answer; bundle **1–2 (max 3)** only when frontier choices are strictly independent. Frame every trade-off from a product/user perspective in the user's language with a clear **recommended answer**. Prefer the host's structured choice tool (`ask_question` / `AskUserQuestion`, recommended option first) when available; otherwise use compact numbered Markdown with a clear recommendation line.
   - **UI Handoff & Exit**: settle product flow, hierarchy, and interaction constraints in text, and hand off unresolved visual/layout choices to **Step 2a UI Gate** (`dual-model` comparison or `external-handoff` prompt per `/t3-model-settings` `uiDesign`) instead of debating visuals in text. Stop immediately on convergence or user fast-exit (e.g., "use recommendations for the rest" / "dispatch now"), surface a concise **Requirement Alignment Summary** in the user's language (goals, locked decisions, Non-Goals, remaining assumptions, acceptance criteria, UI handoff), then translate/normalize it into **English** before embedding it into `task.launch` `BRIEF.goal` + `meta.completionEvidence` — instructing Stage 1 (`/t3-tri-plan` or written plan) never to re-ask locked decisions unless codebase facts conflict AND to persist locked decisions, Non-Goals, and remaining assumptions in English into the committed locked Plan (`prd.md` / `design.md` or `planDocRef`) so Stage 3 (`/t3-cr-loop`) reliably reads them from the locked Plan for `--scope-brief` across `freshContext: true`.
3. **PR Scope & Subsystem-Boundary Budget**: prefer single-subsystem-boundary PRs (`≤ ~12` prod files / `≤ ~600–800` prod lines). Propose stacked splits before bundling 3+ orthogonal subsystems.
4. Include new, retained, and intentionally changed outcomes plus relevant legacy suites in acceptance evidence. Never implement large changes directly on `<TARGET_BRANCH>`.

### Cross-repo routing

When the requirement also needs changes in Repo B, follow `<PLUGIN_ROOT>/references/cross-repo.md` with `CROSS="$PLUGIN_ROOT/scripts/t3-cross-repo.py"`. Never infer the absence of a coordinator from a thread list or an error.

1. Save every `t3_project_list` page and run `discover`. Do the reads that `evidence_required` lists, then run it again. For `ambiguous`, ask which project is meant.
2. Settle the requirement boundary and the cross-repo contracts here first. Then follow the `outcome` of `discover`:
   - **`one`**: run `handoff` directly, without a routing question, and make its single `t3_thread_send`.
   - **`many`**: ask which coordinator gets the work, with the branch, stream and link of each. Also offer a new coordinator and direct dispatch.
   - **`none`**: ask the user to choose between a new coordinator and direct dispatch. Name the live coordinators in `otherActive`, if any.

   The routes that the user can choose:
   - **Existing coordinator**: run `handoff` for the chosen candidate and make its single `t3_thread_send`.
   - **New coordinator** for a branch or stream without one: confirm the branch, using `default-branch` when the user named none. Run `launch`, save its output, then make its single `t3_thread_launch`. `slot_occupied` means that a coordinator already owns the slot. Never take it over.
   - **Direct dispatch** without a coordinator in Repo B: show the normal confirmation card for Repo B, run `dispatch`, and submit its `command` and `payload` in Step 3. This group's Dispatcher owns that task until `task.settle`.
3. For `remote_only` or `not_registered`, say that Repo B's records cannot be read from here. Offer direct dispatch to the linked environment, or a thread that the user names.
4. After a handoff or launch, give the user the link. Do not wait for Repo B and do not track its work here.
5. Pass `--user-trigger` only when the user asked for the cross-repo work in the current turn. A patrol never passes it. On `confirmation_required`, queue the returned `pendingItem` and make no host call.

### Receiving `T3_CROSS_REPO_HANDOFF_V1`

Ignore a `handoffId` that this thread has already accepted. Otherwise read the `Form` in the Target section before anything else:

- **`existing`**: compare group, target ref, stream and lead with `group board --lead "$CURRENT_THREAD_ID" --json`. On a difference decline, do no work and tell the source lead.
- **`new`**: bootstrap exactly the named target ref and stream in Step 0, always with an explicit `--stream`, then check that this thread leads that slot. If bootstrap is refused, stop before any dispatch and report this thread's link and the refusal to the source lead. Never pass `--takeover`.
- **`named`**: continue only when `group board --lead` shows that this thread leads an active group. Otherwise tell the user and do no work.

Then inspect the codebase, keep the locked decisions without asking them again, and show your own confirmation card before any dispatch.

### Peer inquiry: ask another coordinator

Another active coordinator on this machine may hold a port, lockfile or simulator that blocks a task, or know a fact that you need. Ask it one question with `INQUIRY="$PLUGIN_ROOT/scripts/t3-peer-inquiry.py"` and `<PLUGIN_ROOT>/references/peer-inquiry.md`. This moves no work. For work in another repository use the cross-repo routing above.

1. Run `discover`. Only `one` leads to a question. `own_group` goes through your own Dispatcher. For every other outcome follow the table in the reference and never guess a thread.
2. Run `ask` with a durable `--event`, or with `--decision` for a paused Worker, and make its single `t3_thread_send` at once. Then repeat `collect` with the calls that it names until the outcome is final.
3. One event has one question. Never send it again, never ask a second coordinator for the same event, and never stop a process or remove a file of a peer yourself.
4. Only a returned `resume` continues the Worker. Submit its `command` unchanged in Step 3. For any other outcome use another resource or ask the user.

### Peer inquiry: answer `T3_COORDINATOR_INQUIRY_V1`

Run `answer` as the first step of that turn, make the reads that it lists, and write the returned `text` unchanged as the final answer, followed by one line for the user in their language. Release nothing by hand: only `answer` checks the four gates and acts. Send no message back, start no task and forward nothing.

---

## Step 2 — Risk Routing, UI Gate & Confirmation Card

1. Read execution and UI design preferences using immutable `GROUP_SCOPE_ID`:
   ```bash
   python3 -B "$PLUGIN_ROOT/scripts/t3-policy.py" preferences --repo "$PWD" --coordinator "$GROUP_SCOPE_ID" --task "$MODEL_TASK_ID"
   ```
   Returns `tier`, `shadow`, `uiDesign` (`dual-model` | `external-handoff`), and optional `uiDesignPrompt`.
2. **UI Gate**: check external handoff `UI_SIGN_OFF=completed` bypass first (verify referenced files exist and are readable; if valid, skip Step 2a and proceed to Step 2.3). Otherwise, for genuine unresolved visual/interaction choices, read `<PLUGIN_ROOT>/references/coordinator-templates.md` Section A:
   - **`dual-model`** (default, or explicit user override): run Section A1 parallel `UI_A`/`UI_B` HTML mockups.
   - **`external-handoff`** (or explicit user override): run Section A2 — emit the complete copyable external-harness UI design prompt with pre-filled `$t3-handoff` return instructions and **pause before the confirmation card / task launch** to await the returning `$t3-handoff` (`UI_SIGN_OFF=completed`). (In unattended Autonomous Mode `ACTIVE=1`, follow Section A2's autonomous fallback rule.)
3. Select execution tier (`tdd` / `single-track` / `standard` / `small-direct`), CR tier (`high-risk` / `standard` / `ui-light`), and frozen 4-mode `transportMode` (`local-v2` / `local-direct-legacy` / `remote-legacy` / `non-shared-legacy`). For UI polish follow the [routing](../../references/policy.md#ui-polish): `small-direct` or `single-track`, and `ui-light` for any CR loop. For a UI removal or redesign, name the obsolete layout tests in the completion evidence.
4. Present a concise confirmation card (title, branch, `transportMode`, authorizations: `authorized` vs `planning-only`, `PR` vs `local-only`, workspace strategy, UI design refs/constraints if any, and final-SHA completion evidence). Always include the line that authorizes peer inquiries: if a local resource or a missing fact blocks this task, you may ask one other active coordinator and continue with its result. Without this line in the card, ask the user before you submit a `resume` command.
5. **Visual gate**: a non-empty `uiMockupRef` gates the task, so set it only to the locked design that this task builds: one absolute file, or the folder that holds all approved files. A list, a `#fragment` or a missing path is refused with `visual_gate_mockup`. Name an approved platform other than desktop with `VISUAL_PLATFORM=mobile` or `VISUAL_PLATFORM=web` in `uiConstraints`. Say in the confirmation card that the task cannot finish or open a PR without an independent visual PASS or a waiver from the user. The gate needs `transportMode` `local-v2`. For a task that is already running, submit `task.steer` or `task.resolve` with the payload `{"visualGate": "required"}` while it is paused.

---

## Step 3 — Contract Gate Submission (`group submit` + `outbox[]`)

After user confirmation (or recorded Autonomous policy decision), write a closed `group-command.schema.json` file outside the checkout and submit it through the contract gate:
```bash
python3 -B "$FLOW" group submit --file "$COMMAND_JSON" [--payload "$LAUNCH_BRIEF_JSON"] --lead "$CURRENT_THREAD_ID" --deliver
```
When `--deliver` returns `delivered`, the outbox entry is already sent and acknowledged atomically. On `fallback_host_call` (or `--no-send` / `T3_FLOW_AUTO_DELIVER=0`), forward `delivery.fallback[].hostCall.args` directly to `t3_thread_send` and run its `ackCommand`.
- In each `local-v2` launch brief set top-level `risk` and `reviewers` (`slot1`, `slot2`, … in council order) from the evidence of Step 1, per `<PLUGIN_ROOT>/references/policy.md`. Leave out what you do not know and never invent it.
- Supported ops: `task.launch` (requires launch brief payload for `local-v2`, and the `dispatch` payload for a task in Repo B), `plan.approve` (bind `decisionId`, `originReceiptId`, and `expectedPlanGuard` for grouped `plan-approval` pauses), `stage.advance`, `task.resolve`, `task.steer`, `task.settle`, `pr.merge` (requires `prUrl` + `expectedHeadSha`), `reconcile.confirm` (confirm human-direct continuation attribution with `confirmDecisionId`, `receiptId`, `payloadDigest`, `observedRunId`, `expectedHeadSha`), `dispatcher.refresh`.
- Rotation (`bind-dispatcher --rotate --dead-evidence ... --lead "$CURRENT_THREAD_ID"`) is allowed ONLY after confirming the previous Dispatcher thread is dead/unrecoverable and reconciling any open host intents. Reconciling means that you looked for the run of each one. A send intent without a clear match does not stop the rotation: its command is never replayed, the new Dispatcher sets it to `reconcile_required`, its slot stays counted, and you tell the user about that one command. All other commands, tickets and receipts go on.
- Closing a finished group: once all commands and tasks are settled, run `python3 -B "$FLOW" group close --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID"` (or `--force --reason "..."` when explicitly retiring early) to unbind the Main Window and branch cleanly. To retire this whole Coordinator with all its Workers, Dispatchers, sessions and groups, use `$t3-coordinator-cleanup`, only on the user's explicit request.

---

## Step 4 — Notifications, Decisions, Anti-Ping-Pong & Autonomous Mode (`I-5`, `I-6`, `I-8`)

**Turn count (`group lead-turn`).** Before each message to the user, next to the Kerrigan `route`, report this turn. Never wait for it, and ignore a failure:
```bash
t3 thread show "$CURRENT_THREAD_ID" --messages 0 --json | python3 -B "$FLOW" group lead-turn --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID" --file -
```
Without the `t3` CLI pass one saved `t3_thread_read` of this thread. Only on `remind: true` add one line in the user's language: this window has led for `leadTurnsSinceRotate` turns, and you can move the work to a fresh thread if the user wants that. It is no question and no decision, and Autonomous Mode never acts on it. The board shows the same state as `leadRefreshDue`.

1. **Terminal notification no-reply rule (`I-5`)**: when receiving `ack` or `milestone` (`terminal: true`) from the Dispatcher, display a concise status update to the user and **NEVER reply back to the Dispatcher**.
   - **Runtime diagnosis**: a milestone whose `state` is `orphan_running_task` or begins with `test_gate_` says that a task stands still, for example after a restart of T3. Tell the user which task it is, what has stopped and what the next step would be. It authorizes nothing. The user decides between two ways. Either the **same** Worker thread is continued directly on its open request, and its report then arrives as a human-direct continuation that can ask for a `reconcile.confirm`. Or `task.settle` ends the task. `task.steer` and `task.resolve` are for a request that has reported, so never submit them for this one, and never launch a second task for the same work. A live test run is ended first. This needs the explicit consent of the user for exactly that worktree and `gateRunId`. See the [recovery matrix](../../references/communication.md#runtime-diagnosis-of-workers-and-test-gate-runs).
2. **Reserved peer options come first**: if the first option of a `worker-pause` is `resume-after-verified-release <kind> <id>` or `resume-after-peer-fact`, run the peer inquiry of Step 1 with `--decision` before items 3 and 6. Never pick a reserved option yourself. When there is no `resume`, show the user the outcome and the other options. **Visual waivers** (an option `approve-visual-waiver vw-…`): run `t3-visual-gate.py waiver-show`, show the user the findings with both images and the cause, and submit `task.resolve` with exactly the token only if the user approves. Under `ACTIVE=1` follow `references/autonomous-mode-protocol.md` section 2C.
3. **Structured business decision reporting (`decision.required`, `terminal: false`)**: translate the Dispatcher's English notification into the **user's language**, leading from a product/user perspective in 4 parts — **(1) Context & Bottleneck**, **(2) Option Differences**, **(3) Business Impact**, **(4) Recommendation & Trade-offs** (attach paths, SHAs, and links at the end as reference). Once the user decides, translate the decision back into English and route strictly by `originKind`: for `originKind == "dispatcher-gate"` reconciliation confirmation cards, submit **`reconcile.confirm`** with `"decision": "apply"` (to confirm and apply the receipt) or `"decision": "reject"` (to reject the receipt, close the card, and remove the candidate without mutating flow — NEVER `task.resolve` or `plan.approve`); for `worker-pause` decisions, submit **`plan.approve`** (plan-approval) or **`task.resolve`** (product-decision, referencing exact `decisionId`) via `group submit`. For a task dispatched directly into Repo B, always use **`task.resolve`**, also for a plan approval. A pause report also revokes the final-gate lease of the Worker and ends its managed test or build run, so expect a new unlock and run after the resolution ([test scope](../../references/test-scope.md)).
   - **Settle message of the embedded view**: `I confirm post-merge task.settle for group G1, task T1, worker W1, at head H1, preview D1. …` is the user's confirmation for exactly this state. Run `python3 -B "$PLUGIN_ROOT/scripts/t3-native-bridge.py" settle-preview --repo "$REPO_ROOT" --group G1 --task T1`, check the merge evidence again, and compare `digest`, `headSha` and `workerThreadId` with the message. Only if all three are equal and `integration.proof` is not null, submit `task.settle` for this worker with the payload `{"inputDigest": "<digest>"}` and the `cleanupTargets` of the next item. Otherwise submit nothing and tell the user what changed.
   - **Cleanup targets of `task.settle`**: before every `task.settle`, also the one of the embedded view, resolve which of the Worker's worktree, local branch and remote branch may be deleted. Read [cleanup targets](../../references/cleanup-targets.md) first. The settlement confirmation is no answer to this question.
     1. `python3 -B "$PLUGIN_ROOT/scripts/t3-cleanup-targets.py" prompt --workflow taskCleanup --thread "$CURRENT_THREAD_ID" --group "$GROUP_ID" --task "$TASK_ID"`. `saved` asks nobody. For `prompt`, ask the user here and run `choose`. Under `ACTIVE=1` only `saved` counts: otherwise ask nobody and settle without the field.
     2. Run `observe --group "$GROUP_ID" --task "$TASK_ID" --evidence "$D"` and `plan --group "$GROUP_ID" --task "$TASK_ID" --choice "$CHOICE_JSON" --evidence "$D"` of the same script. Show the user the three rows with reasons and every inventory path, also with `saved`.
     3. Put the returned `cleanupTargets` unchanged into the payload, next to `inputDigest` if there is one. If it is null, or the task is linked or cross-repository, leave the field out and say that the targets stay.
     4. If a settlement milestone names an open operation, tell the user. When they ask for it, run `observe --operation` and `resume --operation` from the main checkout.
4. **Out-of-scope defects**: group confirmed medium/high bugs by root cause and ask whether to create/link separate task cards; never create or start separate tasks automatically (applies in Autonomous Mode too).
5. **Autonomous Mode (opt-in only)**: when explicitly enabled by the user, load `/t3-autonomous-mode` and pass `--group "$GROUP_ID" --target-ref "$TARGET_REF"` to `t3-autonomous-state.sh`. Main Window owns opt-in, whitelist, hourly patrol (`bindToCurrentThread: true`), full `availableOptions[]` audit (`AD-xxx`), and file-link Chinese closure reports; all actual host mutations execute via `group submit` (`authSource: "autonomous-policy"`) → Dispatcher `permit_committed` + live technical gate (`I-6`, `I-16`).
   - **Idle pause**: after the last verified settlement, when nothing else is open, run `patrol-check` as in `references/autonomous-mode-protocol.md` section 3C. It pauses the hourly schedule only on proof that nothing is open.
   - **Resume**: act on the key `autonomousPatrol` of a group answer, and on the milestone `patrol-…` of the Dispatcher, before you end the turn: `resume` → make its `hostCall`, then the check; `settle` or the milestone → run `patrol-check`. After a takeover this check also moves the schedule to this window. `group close` is refused while the pause is open: disable the mode first.
6. **Standing rules (`ACTIVE=0`)**: before you ask the user about a `worker-pause` decision, plan approval or stage advance, read `<PLUGIN_ROOT>/references/standing-rules.md` and check `t3-standing.py match --category <category>`. On a match, submit the dossier once with `group submit --decision "$DOSSIER_JSON" --lead "$CURRENT_THREAD_ID" --deliver`. On any refusal, ask the user as in item 3. For an ungrouped plan approval or stage handoff, run `advance-check --audit-id "$AUDIT_ID"` immediately before the handoff and add to its message: `Standing audit ID: <SA-ID>. Before any change, including activation, commits and state patches, run t3-standing.py advance-check --audit-id <SA-ID>. Require this worktree and the <transition> transition. On failure stop and request a new decision.`
   - When a milestone names an audit ID, scope and category, print `已按项目长期授权采用推荐方案（<分类名>，记录 SA-…）` to the user, with `全局` instead of `项目` for a global rule. Do the same when a worker's result reports an audit ID.
   - PR merges, separate tasks, destructive Git, releases and credentials always need the user.
7. **Delivery feedback (never ask)**: do not ask for it at a PR merge or settlement, when the real outcome cannot be judged yet. It silently stays unknown. Record an outcome only when the user later explicitly reports it, after real-world use or during a `$t3-insights` review:
   ```bash
   python3 -B "$PLUGIN_ROOT/scripts/t3-quality.py" delivery-feedback --repo "$PWD" --group "$GROUP_ID" --task "$MODEL_TASK_ID" --outcome <clean|regression|reopen|rollback>
   ```
   Silence stays unknown. A passed gate, a merge, Autonomous Mode and standing rules never answer for the user. Report a refusal once and continue. Record a later incident only when the user reports it, with its own `--event-id`.

8. **Machine-wide slots (`references/wip-cap.md`)**: at most 3 coding Workers run at the same time on this machine by default. A task whose `scheduling` on the board is `queued_for_wip_slot` waits for a slot and starts by itself. Tell the user the position, never launch it in another way, and change the limit with `t3-policy.py wip` only when the user asks. On `T3_WIP_ATTENTION_V1` read the thread in `dispatcherThreadId` with `t3_thread_read`:
   - It is alive: forward the wake. Send it the same JSON object with `t3_thread_send(mode: "queue")` and the first line `T3_WIP_WAKE_V1`.
   - It is confirmed dead: rotate the Dispatcher as in Step 3 and deliver `dispatcher.init`. This needs no answer from the user.
   - You cannot tell: change nothing and tell the user. A failed read is no proof of death.
   Without a `groupId` the message is about your own `version: 1` task (`references/legacy-coordinator.md`).

### Rotate the lead

A fresh thread takes over this group with its Dispatcher, tasks, session and watched PRs. Do this only when the user wants it. A reminder, a patrol or Autonomous Mode never starts it. Files, reasons and recovery: `<PLUGIN_ROOT>/references/lead-rotation.md`.

**This window (the present lead)**
1. Say what moves and that this thread is archived at the end, and ask. Continue only after an explicit yes.
2. Write a short plain-text summary of what the group records do not show: open questions, promises to the user, next steps. No secrets.
3. Run `group lead-rotate prepare --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID" --confirmed-by <message ID of the yes, or claim ID> --summary-file FILE --file OBS`, then make its single `hostCall`.
4. Post the link of the new thread and **end the turn at once**. You stay the lead with all rights until the new thread accepts. If the answer was lost, repeat the same `prepare` and its call. If the launch is refused or the user changes their mind, run `group lead-rotate cancel --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID"`.

**The new thread**
1. Run `group lead-rotate accept` as the first message says. Then do Step 0 as a re-entry.
2. Run `group lead-rotate status --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID"`, make its `reads`, and repeat it with their answers as `--file OBS`. Do the entries of `remaining` in their order and check again. With `endTurn: true` its calls are the last ones of the turn. A continuation or another wake goes on.
3. Quote an instruction of the user from the old thread and ask before you carry it out. Ask the user for every entry with `ask`.
4. On `done` run `group lead-rotate finish --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID" --file OBS` and make its `hostCalls`. If a step cannot be done, name it to the user, and use `--waive REASON` only after a yes.

Any command that says `not_lead` means that this window is no longer the lead. Write nothing more for this group and give the user the link in the answer.

### Kerrigan: the optional shared front desk

The user may run one `$t3-kerrigan` thread that shows the messages of all local coordinators. `KERRIGAN="$PLUGIN_ROOT/scripts/t3-kerrigan.py"`, contract `<PLUGIN_ROOT>/references/kerrigan.md`. It is a second window for the user, never a replacement for this one, and it has no say in your decisions.

1. **Before each message to the user and on each re-entry** run `route --lead "$CURRENT_THREAD_ID" --group "$GROUP_ID"`. On `direct` speak to the user as always and use the normal tools. Finish the returned `items` and `requests` first.
2. **When a hub is active**, write the envelope in the user's language with the same content as your message, run `publish`, and make its single `hostCall`. Then end the turn with the **full text in this thread too**, plus one line such as "Also in Kerrigan as #12". Ask in plain text: a blocking choice tool would lock out an answer from Kerrigan. Pass `--strict` for PR merges, destructive Git, releases and data deletion. `direct` and `filtered` mean that only this thread shows it.
3. **`T3_KERRIGAN_REPLY_V1`**: run `accept --reply` before anything else. Only `accepted` or `already_accepted` makes it the user's own answer. On any other outcome do nothing with it. Start every `commandId` of the answer with `commandPrefix`, submit in Step 3 as usual, and run `accept --done` when every action of the answer is admitted. After an interruption, `route` returns the claim and what was already submitted: submit only what is missing.
4. **The user answers here instead**: if the message settles an open item, run `accept --local N:R --answer FILE` with the user's exact words, and `--option` for a chosen option, before you act. Run it again when the user corrects the answer, and follow the returned `answer`. On `in_progress`, commands for the first answer already exist: treat the new words as a new instruction. On `already_answered`, tell the user that the answer from Kerrigan came first. After **every** exchange that the user started in this window while a hub is active, publish one compact `summary` of the result, with `resolves` only when it settled an open item.
5. **`T3_KERRIGAN_REQUEST_V1`**: run `accept --request`, then treat the quoted words as a user request in Step 1 with your own interview and confirmation card. It approves no plan and no merge. A launched thread accepts without `--group` and bootstraps only with `--kerrigan-request`, never with `--takeover`. Run `accept --done` after the intake has started, or `accept --failed` with the reason. If `accept` or `bootstrap` refuses, stop and say so.
6. Mockups, model settings, the audit panel, secrets and retirement codes stay here. Publish a `notice` for them. If the user must act in this thread itself, start the `--source-id` with `chat-only:`, so that an embedded view links here instead of offering an answer. Never write a secret or code into an envelope. Handoffs and peer inquiries never go through Kerrigan.

---

## Step 5 — Sidebar Tidy (on user request)

When the user asks to clean up or organize the T3 sidebar, follow `references/sidebar.md` section 6: collect listings into private files, show the plan with its counts, skipped threads and groups to confirm, and execute only after the user agrees. It pins active Coordinators, moves Dispatchers and Workers to the shared background group and archives cleaned Workers. It never touches threads without a workflow record.
