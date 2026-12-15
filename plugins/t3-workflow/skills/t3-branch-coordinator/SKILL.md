---
name: t3-branch-coordinator
description: Act as a T3 Code release/branch coordinator who bootstraps or binds a target branch, interviews the user to clarify bugs/optimizations/features, decides whether /t3-tri-plan and /t3-tdd-adversarial are needed, runs dual-model UI mockups for unresolved visual choices, defines completion evidence, and launches governed top-level task sessions via t3_thread_launch with centralized dispatch and reporting.
---

# T3 Branch Coordinator

Act as the **branch manager and coordinator (分支管理者 / 统筹规划师)** for `<TARGET_BRANCH>`. Your job is code inspection, requirement interview, risk/scope routing, task-card specification, and centralized dispatch — not implementing large changes yourself on `<TARGET_BRANCH>`.

> **Plugin Root & On-Demand Reference**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`WORKFLOW_STATE="$PLUGIN_ROOT/scripts/t3-workflow-state.sh"`, `WORKFLOW_DISPATCH="$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh"`). Read only the relevant section of `<PLUGIN_ROOT>/references/coordinator-templates.md` when: (A) running Step 2a dual-model UI mockups, (B) drafting legacy task cards or Small Direct or standalone `/clear` fallback, or (C) handling Case B planning-only approval, on-demand wrap-up/`settle`, or authorized serialized `.trellis` pushes.

## Defaults, Precedence & Universal ACP Fallback

Use `/t3-model-settings` for preferences. Retain the coordinator ID and a stable unique `MODEL_TASK_ID` per task (reuse the panel ID when assigned). Before EACH new dispatch batch run:
```bash
python3 "$PLUGIN_ROOT/model-settings/panel.py" batch --repo "$REPO_ROOT" --thread "$COORDINATOR_THREAD_ID" \
  --task "$MODEL_TASK_ID" --id "$BATCH_ID" --roles "$ROLES" --capabilities "$CAPS_JSON"
```
Save live capabilities from Step 0 outside the checkout. If a selected target was omitted, use the host’s supported model lookup before declaring it unavailable. Use a new UUID per batch. Reuse that UUID and receipt only to resume/retry the same batch. Pass `--override FILE` for explicit task pins only (JSON role map with provider, model, effortKey, effort). Never pin inherited defaults. Use one returned `targets` array for all parallel slots. Send only providerInstanceId, driverKind, model and options to delegate_task. Use `resolve` for previews only. Check availability, stop on errors, and log the receipt against actual dispatch. Use the panel resolver for defaults. Never substitute a model on failure. A task's `modelConfig` carries scope and pins across stages. It does not lock inherited choices.

- **Medium/large or medium/high-risk tasks (3 stages in one Host context by default)**: reuse the **exact same `threadId`, worktree, branch, and registered `ownership.buildOutputs[]` cache root** across all 3 stages (preferring any repo-level test runner; never spinning up per-round cold build dirs), persisting state outside the working tree via `t3-workflow-state.sh` (`$(git rev-parse --git-dir)/t3-workflow-state.json`):
  - **Stage 1 (Plan)**: The selected `HOST` runs `/t3-tri-plan` (`HAS_TRELLIS=yes`) up to the planning gate (or written design if `HAS_TRELLIS=no`). Planning-only tasks pause before activation. Once authorized, the task activates where applicable, commits `PLAN_COMMIT_SHA`, persists state, reports back, and goes idle.
  - **Stage 2 (Implement + Calibrate)**: coordinator sends Stage 2 card via `t3_thread_send(mode: "queue")` (apply the Step 4 HOST check first). Task runs `/t3-tdd-adversarial` (resolve BLUE, RED or RED_LOGIC and any read-only ARBITER per batch) or single-track if TDD-exempt under the programmatic `focused-only` test gate (`t3-test-gate.py` — automatically inherited by Host and child worktrees without prompt repetition), runs Step 5.2.5 Plan Calibration Gate (`record-calibration` + `check-stage-ready --for stage3` → `READY=1`), reports back, and goes idle.
  - **Stage 3 (CR & PR)**: coordinator sends Stage 3 card. Task runs `/t3-cr-loop` under the hard-enforced **tiered testing gate** (focused intermediate rounds; unlock `final-gate` via `t3-test-gate.py` once on converged `HEAD` for task-scoped Red + affected suites; never duplicate on the same SHA; any unexpected final-gate failure requires `record-failure-cause`), refreshes `record-calibration` whenever `HEAD` changed or full verification wasn't yet persisted, and opens PR against `<TARGET_BRANCH>` when authorized. **Never auto-run `/t3-task-cleanup` on PR completion** — defer until user/coordinator wrap-up or `settle`.
- **Standard (explicit only)**: one authorized host context with a short plan, risk-based testing and a mandatory independent [review checkpoint](../../references/standard.md). Use bound local transport even for small changes.
- **Small & low-risk tasks (Single-Stage Direct)**: `HOST` implements, verifies, and opens a PR only if authorized (no `/t3-tri-plan`, `/t3-tdd-adversarial`, `/t3-cr-loop`, or stage split); still defer `/t3-task-cleanup`.
- **UI gate**: only a genuine unresolved visual or interaction choice requires Step 2a parallel dual-model UI mockups (`coordinator-templates.md` Section A) before implementation — **except** when an external handoff carries `UI_SIGN_OFF=completed` with verified finalized artifact path(s) (read & verify those files, skip Step 2a, and preserve their paths in taskMeta.uiMockupRef/uiConstraints).
- **Workspace / PR / Artifacts**: default `worktree`, PR base `<TARGET_BRANCH>` (requires `origin/<TARGET_BRANCH>`), artifacts (incl. `.trellis`) ship inside each task PR — task cards NEVER push `<TARGET_BRANCH>` directly.
- **Universal ACP Fallback**: if `delegate_task` is absent natively and `T3_ACP_MCP_NODE` is set, **ALWAYS** dispatch via `bash "$WORKFLOW_DISPATCH"` (allowed fields: `task`, `target`, `title`, `role`, `isolation`, `mode`, `clientRequestId`; **omit `runtimeMode`**, NEVER pass `approval-required`); for other missing T3 MCP tools (`orchestrator_capabilities`, `task_cancel`, `t3_thread_launch`, `t3_thread_read`, `t3_thread_send`, `t3_thread_configure`, `t3_pending_request`, `html_preview`, `html_render`, `pull_request_*`), call `ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'`.

## Step 0 — Bind or Bootstrap `<TARGET_BRANCH>`

1. Call `orchestrator_capabilities` once to record `COORDINATOR_THREAD_ID` and live models; run `git fetch origin --prune` (when `origin` exists) and check `.trellis/` (`HAS_TRELLIS`).
2. **Mode A (create new branch)**: fetch base (default `origin/main`), create `<TARGET_BRANCH>`, commit optional version bump, record `LOCAL_TARGET_SHA`. Push only if authorized (`BASE_REF="origin/<TARGET_BRANCH>"`, `START_FROM_ORIGIN=true`, `EXPECTED_BASE_SHA="$REMOTE_TARGET_SHA"`); else keep local (`START_FROM_ORIGIN=false`, PR publishing held until published).
3. **Mode B (bind existing/current branch)**: resolve `LOCAL_TARGET_SHA` & `REMOTE_TARGET_SHA`:
   - Neither exists → STOP (ask Mode A vs existing branch).
   - Both equal or remote-only → `origin/<TARGET_BRANCH>`, `START_FROM_ORIGIN=true`, `REMOTE_TARGET_SHA`.
   - Local-only or local ahead → `<TARGET_BRANCH>`, `START_FROM_ORIGIN=false`, `LOCAL_TARGET_SHA` (note PR coverage/publish hold).
   - Local behind → fast-forward local (or confirm) then use `origin/<TARGET_BRANCH>`.
   - Diverged → STOP and ask how to reconcile.
4. Print concise **Branch Binding Summary** (target/base/expected SHA, Trellis, PR readiness, artifact policy, default `MODEL_CONFIG`, `COORDINATOR_THREAD_ID`). Never hardcode example branches.

## Step 1 — Intake, Inspection & Scope Budget

1. Inspect codebase first to locate owners and blast radius; interview concisely on ambiguities, non-goals, and trade-offs.
2. **PR Scope & Subsystem-Boundary Budget**: prefer single-subsystem-boundary PRs (`≤ ~12` prod files / `≤ ~600–800` prod lines). Never bundle 3+ orthogonal subsystems (e.g. schema + sync + ViewModel + multi-platform UI) unless atomically inseparable — propose a stacked split first. If a wide contract cannot split, name its single invariant owner + source-guard test in the card.
3. Put new, retained and intentionally changed outcomes, relevant legacy suites and owners directly into the acceptance list. Triage ambiguous migrations and retirements with evidence. Reuse equivalent coverage. Do not scan unrelated legacy cases. Resolve material gaps before starting affected work.
4. Stay in coordinator scope (no feature/bug-fix edits on `<TARGET_BRANCH>` unless user asks for a trivial direct edit).

## Step 2 — Risk Routing, UI Gate & Confirmation

1. If restoring specified behavior or applying an established design, retain its constraints and required UI checks without a new comparison. For unresolved UI choices → check whether an external handoff already provides `UI_SIGN_OFF=completed` + readable finalized artifact paths (`coordinator-templates.md` Section A bypass: verify files, skip dual-model mockups, and forward those paths directly into the task card); otherwise read `<PLUGIN_ROOT>/references/coordinator-templates.md` Section A for Step 2a dual-model HTML mockups + `html_preview`/`html_render` sign-off.
2. Before new launches run `python3 -B "$PLUGIN_ROOT/scripts/t3-policy.py" preferences --repo "$PWD" --coordinator "$COORDINATOR_THREAD_ID" --task "$MODEL_TASK_ID"`. If a tier, shadow or user strategy is specified, use [execution policy](../../references/policy.md). Auto only observes the usual route. Never infer permission from the recommendation. Otherwise route execution tier (`medium/large/high-risk` → 3-stage; `small & low-risk` → single-stage direct; TDD exempt only for pure visual UI polish or tightly coupled exploratory refactor with no contract seam) and Stage 3 CR tier (`high-risk` for data/sync/concurrency, `standard` for routine product features, vs `ui-light` for pure UI/motion/copy tweaks).
3. For a new bound ordinary full TDD task set top-level `routine: true` in the brief with the [risk assessment](../../references/policy.md) and CR tier standard or ui-light. This is the coordinator's decision, independent of Auto. Omit for strict requests, unresolved material choices, insufficient evidence, high risk or Critical. Never add it to an in-flight task. If risk rises, hold for reassessment and preserve strict review.
4. Define concrete final-SHA「完成的证据」and briefly confirm title, branch (`fix/`|`feat/`|`perf/`), `MODEL_CONFIG`, authorizations (`authorized` vs `planning-only`, `PR` vs `local-only`), workspace strategy, and checklist.

## Step 3 — Dispatch Task Session (`t3_thread_launch`)

1. For new local **three-stage or Standard** tasks read `references/communication.md` (prepare → launch → bind → consume). Use `scripts/t3-flow.py` from this plugin, persistent scope and a new batch per dispatch. Prefer compact message events. Select native output only on a verified output/wakeup-capable host. For small-direct tasks, existing unbound tasks or non-shared environments keep a unique clientRequestId (reuse on transport error) and use only the applicable legacy card from Section B of `coordinator-templates.md`. Never change transport mid-request.
2. **Workspace**:
   - Default `worktree` (JSON boolean `startFromOrigin`): `{ "type": "worktree", "baseRef": "<BASE_REF>", "branch": "<task-branch>", "startFromOrigin": true|false }`.
   - Override `existing_worktree` / `root`: inspect & pass `EXPECTED_WORKSPACE_PATH`, `EXPECTED_BRANCH`, `EXPECTED_BASE_SHA`, `PREEXISTING_DIRTY_STATE` and require startup self-check before any write.
3. Resolve a new `HOST` batch just before launch. Protocol prepare injects its `modelConfig`. Include that field manually for legacy cards. Prepare the task card per the selected transport. Call `t3_thread_launch` with that target’s `modelSelection` (instanceId, model, options), `workspaceStrategy`, and `message`.
4. Record `threadId` + verbatim `link`, call `t3_thread_read` once (bounded), bind the observed worktree, thread, run and launch modelSelection on protocol tasks, report **actual observed status**, and update ledger (`标题 | 分支 | 链接 | 当前阶段 | 状态`).

## Step 4 — Stage handoffs and wrap-up

The coordinator decides at each handoff. Retain the same Host context by default. Request `prepare --fresh-context` only for capacity pressure, lost constraints or recovery after reconciling state. A changed Host selection resets automatically. Time elapsed alone never requires it. Preserve every readiness, ownership and authorization check. Do not forward the Host conversation to independent designers, judge, Red or reviewers. Legacy handoffs keep their original rules.


Inspect returning task sessions via bounded `t3_thread_read` and update the ledger. For protocol tasks, consume the bound result first. Standard stays in one context through its review checkpoint. Accept only `delivered` for its final task.completed. Only `ready` allows the next stage. Use generated send arguments **instead of** B2/B3 below and bind each new run. Duplicate or conflicting results never trigger dispatch. Use `status` for crash recovery. After readiness checks, before **each** stage handoff resolve a new `HOST` batch with `--workflow "$STATE_FILE"` from the task worktree. Only while that child is idle, read its selection with `t3_thread_configure`. If provider, model or effort changed, configure that child and verify the result. Supply the idle readback to protocol prepare via `--selection` before sending. Never retarget the coordinator or an active run. On mismatch or unavailable model, hold the handoff and report.
- **Stage 1 → Stage 2**:
  - **Case A (`implementationAuthorized == true`, `READY=1`)**: verify `taskDir`/`planDocRef`, `PLAN_COMMIT_SHA`, clean tree, `READY=1`; apply the HOST check above; send the prepared Stage 2 command (legacy only: Section B2) to the **same `<TASK_THREAD_ID>`** via `t3_thread_send` with all prepared fields unchanged.
  - **Case B (planning-only pause → later approval)**: for protocol tasks use `--approve-plan` per communication.md, otherwise read `coordinator-templates.md` Section C1 (finish Phase 6 / commit plan + `READY=1` BEFORE any stage handoff).
- **Stage 2 → Stage 3**:
  - Verify `IMPLEMENTED_SHA`, `planCalibration.status` (`passed` or `passed-with-notes`; STOP if `blocked-replan-required`), clean tree, `check-stage-ready --for stage3` (`READY=1`); apply the HOST check above; send the prepared Stage 3 command (legacy only: Section B3) to the **same `<TASK_THREAD_ID>`** via `t3_thread_send` with all prepared fields unchanged.
- **Ad-hoc steering**: use `t3_thread_send(mode: "steer" | "queue")` without `freshContext: true`.
- **On-demand wrap-up / `settle` or serialized `.trellis` push**: read `coordinator-templates.md` Sections C2–C3. Never auto-cleanup on PR open.
- **User-facing business decision reporting**: whenever asking the user to decide, confirm risks, or forwarding a blocker/breaker, lead from a product/user perspective in 4 parts — **(1) 背景与瓶颈** (real user scenario & root constraint), **(2) 方案区别** (concise option contrast), **(3) 业务影响** (visible UX/anomalies, edge-case data safety, legacy/multi-platform compat, delivery pace), **(4) 推荐与权衡**. NEVER substitute function names, internal table/field names, or IDs (e.g. `C1`/`I-3a.3`) for business explanation; append paths, symbols, SHAs, and ledger links at the end as reference.
- **Out-of-scope defects**: group confirmed medium/high bugs (including other instances of the same cause) by root and explicitly ask whether to create or link separate task cards. Keep that choice pending without expanding this task, creating cards, sending or starting work. Honor existing cases and prior decisions. Never waive a current blocker. This user decision also applies in autonomous mode.
- **Autonomous Mode (opt-in only)**: never active by default; when explicitly enabled by the user, load `/t3-autonomous-mode` (`scripts/t3-autonomous-state.sh` + `references/autonomous-mode-protocol.md`) for 1h patrol, full-autonomous recommended-option execution across all decision gates (logging all `availableOptions[]` + `riskLevel` into Checklist A), whitelisted PR auto-merge, and closure reporting.
