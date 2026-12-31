# T3 Branch Coordinator — Templates, UI Gate & Cold-Path Procedures (On-Demand Only)

Read the relevant section of this file **ONLY** when:
- **Section A**: unresolved visual or interaction choice (Step 2a UI Design Gate: `dual-model` mockups or `external-handoff` prompt generation).
- **Section B**: legacy or Small Direct cards (or standalone `/clear` fallback).
- **Section C**: handling Case B (planning-only → later approval), on-demand wrap-up / `settle`, or authorized serialized `.trellis` pushes.

---

## Section A — Step 2a UI Design Gate (Unresolved Choices Only)

Skip Step 2a for a specified fix or established pattern. Keep visual constraints and check real behavior. Never create a comparison event without an actual comparison.

> **External Pre-Approved Handoff Bypass (`UI_SIGN_OFF=completed`)**: when the incoming message is a `/t3-handoff` payload (or explicit user handoff) with **`UI_SIGN_OFF=completed`** and absolute path(s) to externally finalized UI design files (HTML/Markdown/images), **first read and verify those files exist and are readable** — if valid, summarize the key visual/interaction constraints, **skip Sections A1 & A2 below (do NOT launch dual-model designers, emit another prompt, or record a UI comparison)**, proceed directly to Step 2 risk routing & Step 3 task-card launch, and pass the verified design and constraints in `taskMeta.uiMockupRef`/`uiConstraints` (legacy B1 and B2 UI fields). `uiMockupRef` is one absolute path: the approved file, or for several files the folder that holds them all, such as `artifacts` of the handoff bundle. List the single files in the goal, because the Worker names each one with `--design`. If any referenced file is missing/unreadable or `UI_SIGN_OFF != completed`, fall through to the configured mode below.

**Mode Resolution**: inspect `uiDesign` (`dual-model` default vs `external-handoff`) and optional `uiDesignPrompt` returned by `python3 -B "$PLUGIN_ROOT/scripts/t3-policy.py" preferences --repo "$PWD" --coordinator "$GROUP_SCOPE_ID" --task "$MODEL_TASK_ID"`. An explicit user instruction in the current turn (e.g. `"用外部 Claude 设计"` or `"直接双模型出图"`) always overrides the saved preference for that turn.

### A1. Mode `dual-model` (Default — Parallel `UI_A`/`UI_B` Comparison)

1. Resolve one new `UI_A,UI_B` batch via the coordinator command. Use its two targets in order. Assign a unique `clientRequestId` per slot and launch 2 parallel read-only delegates via `delegate_task` (`role: "design"`, `isolation: "shared"`, `mode: "async"`; **omit `runtimeMode`** — NEVER pass `approval-required`; under ACP fallback ALWAYS invoke `bash "$WORKFLOW_DISPATCH" --provider ... --model ... --options-json ... --role design --isolation shared --mode async --client-request-id ... --task-file ...`):
   - Use `targets[0]` for Designer A and `targets[1]` for Designer B, including their resolved options.
   - Record each slot's `clientRequestId`, `taskId`, and verbatim `link`.
   - **Async recovery**: follow `next` (never poll); retry unconfirmed transport error with exact original `clientRequestId`; never re-launch a slot with a `taskId`; handle `hasPendingQuestion` via `t3_pending_request`, surface `pendingApproval` to user, cancel unneeded slots via `task_cancel`.
2. Brief both designers in **English** with existing UI files/design system, requirements, and platform constraints; ask for a self-contained HTML visual mockup (≤2000px or cleanly split sections; mockup UI copy follows the target product's UI language) + English trade-off notes without editing source files.
3. Run `html_preview`, then `html_render` inline (`height = min(max(contentHeight, 80), 2000)`). Prefer **randomized blind labels** (`Option A` / `Option B` — flip which of `UI_A` / `UI_B` gets `Option A` randomly per task so position never reveals the model, unless the user asks to show model names upfront), then reveal each option's actual provider, model, and effort once the user picks, merges, or rejects both.
4. **Record UI selection metrics (best-effort, non-blocking)**: once the user decides, if local workflow metrics are enabled, log one `comparison` event so `$t3-insights` and `$t3-model-settings` can track personal UI preferences (`UI_A` / `UI_B` win rates). Skip silently if collection is disabled:
   ```bash
   python3 -B "$PLUGIN_ROOT/scripts/t3-quality.py" comparison --repo "$REPO_ROOT" \
     --coordinator "$COORDINATOR_THREAD_ID" --task "$MODEL_TASK_ID" \
     --event-id "ui-gate:${BATCH_ID}" --source ui_gate --role UI --problem ui --reason exploratory_ab \
     --blind --candidate "${UI_A_PROVIDER}/${UI_A_MODEL}@${UI_A_EFFORT}" \
     --candidate "${UI_B_PROVIDER}/${UI_B_MODEL}@${UI_B_EFFORT}" \
     --winner "${WINNER_PROVIDER}/${WINNER_MODEL}@${WINNER_EFFORT}" --outcome selected
   ```
   (Use each slot's exact `providerInstanceId` from the resolved batch target; omit `--blind` if model names were shown upfront; omit `--winner` when `--outcome all_rejected`; use `--outcome merged` with the primary winner when merging both designs; omit `@effort` when a model has no effort option.)
5. Pass key visual/interaction constraints + approved HTML mockup (inline or worktree-readable path) into the task card.

### A2. Mode `external-handoff` (Prompt Generation → External Harness Design → `$t3-handoff` Return)

1. **Zero internal UI delegates**: do **NOT** resolve a `UI_A,UI_B` batch, do **NOT** launch dual-model designers, and do **NOT** record a UI comparison event.
2. **Generate a complete, ready-to-copy external UI design prompt** and pause BEFORE Step 2 confirmation card / Step 3 `task.launch`. Output ONE self-contained fenced Markdown block so the user can copy-paste it directly into another harness (Claude Desktop Code/Cowork, Claude Code CLI, Codex, etc.), dynamically filling every real value from Step 0 & Step 1:
   ````markdown
   请帮我为以下需求设计高保真 UI 视觉与交互方案，与我迭代确认直至我明确拍板，然后通过 `$t3-handoff` 把定稿交回 T3 Code 统筹线程。

   ## 1. 项目与设计系统上下文
   - **项目路径**：`<PROJECT_PATH>`
   - **目标分支**：`<TARGET_BRANCH>`（若绑定逻辑组：`--stream <STREAM>`）
   - **现有 UI / 设计令牌参考**：<列出 Step 1 已核查的相关页面、组件、设计令牌文件与平台/深浅色/无障碍约束>

   ## 2. 需求目标与已拍板边界（请勿推翻，除非发现视觉冲突）
   - **目标与用户场景**：<核心场景与预期结果>
   - **已拍板产品 / 交互决策**：<逐条列出 Step 1 已拍板项>
   - **明确 Non-Goals**：<逐条列出不做项>
   - **剩余假设**：<如有则列出，无则写“无”>

   ## 3. 本次待设计 / 待拍板的视觉与交互要点
   <列出需要通过原型对比或探索确定的具体页面、布局层级、核心交互与加载/空态/错误态>

   ## 4. 附加设计要求（仅当 `uiDesignPrompt` 非空时包含）
   <原样附入 `/t3-model-settings` 中配置的 `uiDesignPrompt`>

   ## 5. 产出规范与零仓库污染
   - 请产出可直接预览的自包含 HTML 视觉原型（以及必要的简洁设计说明 Markdown / 截图），不要修改业务源码。
   - **严禁在业务 Git 仓库工作树内遗留草稿文件**；请把临时产物放在仓库外目录，或在交接时通过 `--copy-artifact` 复制到 `~/.t3/scratch/handoffs/`。

   ## 6. 定稿后回传给 T3 Code 统筹（必须等我明确拍板后再执行）
   当我明确确认视觉方案定稿后，请使用 `$t3-handoff`（或在宿主机执行下方命令，**严禁传 `--wait`**）将定稿回传至当前统筹线程，并标记 `--ui-sign-off completed` 以便 T3 跳过双模型出图直接进入派卡：
   ```bash
   bash "<PLUGIN_ROOT>/scripts/t3-handoff.sh" dispatch \
     --project "<PROJECT_PATH>" \
     --target-branch "<TARGET_BRANCH>" \
     [--stream "<STREAM>"] \
     --source "<你的 Harness 名称，如 Claude Desktop / Codex>" \
     --ui-sign-off completed \
     --slug "<short-slug>" \
     --copy-artifact "<定稿.html绝对路径>" \
     [--copy-artifact "<设计说明.md绝对路径>"] \
     --summary "<定稿视觉与交互要点摘要>" \
     --decisions "<已拍板决策摘要>" \
     --non-goals "<明确 Non-Goals>" \
     --open-app
   ```
   - 路由说明：`t3-handoff.sh` 会按 `(--target-branch[, --stream])` 自动投递回当前活跃统筹线程，不会重复新建统筹（仅当未绑定分支或存在多候选时才追加 `--thread-id "<CURRENT_THREAD_ID>"`）。
   - 若你在无宿主机 `t3` CLI 权限的沙箱环境（如 Claude Desktop Cowork VM），请把定稿保存到宿主机挂载目录，并输出上述可直接一键执行的宿主机命令给我。
   ````
3. **Pause & Resume Contract**: tell the user concisely that this coordinator thread is paused waiting for the returning `$t3-handoff` delivery (and remind them they can reply `"改用双模型出图"` to switch to Section A1 on the spot without changing saved settings). Once `$t3-handoff` lands in this thread with `UI_SIGN_OFF=completed`, the **External Pre-Approved Handoff Bypass** above verifies the artifact paths, summarizes constraints, skips Step 2a, and proceeds directly to the Step 2 confirmation card & Step 3 `task.launch`.
4. **Autonomous Mode (`ACTIVE=1`) Guard**: during interactive user intake, `external-handoff` still outputs the prompt above normally (the user is actively conversing). If an **unattended** Autonomous Mode patrol/turn reaches Step 2a under `external-handoff`, do NOT stall overnight: if `UI_A`/`UI_B` can run, fall back to **Section A1 (`dual-model`)** and log `record-decision` with full `availableOptions[]` (`["保持 external-handoff 等待人工在外部 Harness 设计并回传", "在无人值守模式下回退至 T3 内双模型并行出图并选优"]`); only queue a Checklist B `external-blocker-requires-human` item if `dual-model` is also unavailable. A standing rule for `ui-design-signoff` applies only with `ACTIVE=0` and only to choosing between mockups that exist ([standing-rules.md](standing-rules.md)).

---

## Section B — Standalone and legacy task cards

For new local three-stage protocol tasks follow [communication.md](communication.md) instead of B1–B3. Keep the templates below for small-direct tasks, in-flight unbound tasks and workers without shared local state. Never combine legacy callbacks with protocol results.

Dynamically fill `<TARGET_BRANCH>`, `<BASE_REF>`, `<EXPECTED_BASE_SHA>`, `<MODEL_CONFIG>`, `<COORDINATOR_THREAD_ID>`.

### B1. Stage 1 / Small Direct Launch Card (`t3_thread_launch` `message`)

```markdown
## Task Goal
<English goal, background, locked product decisions, explicit Non-Goals, and remaining assumptions (locked decisions are settled: Stage 1 escalates via decision.required in English ONLY when codebase facts conflict, and MUST persist locked decisions, Non-Goals, and remaining assumptions verbatim in English inside the committed locked plan prd.md/design.md or planDocRef so Stage 3 reads them across freshContext for --scope-brief); if UI changes apply, include approved constraints and HTML mockup path/content>

## Authorization & Model Configuration (Overrides Skill Defaults)
- Implementation Authorization: <Authorized to implement / Planning-only pause before activation>
- Publish Authorization: <Authorized to open/update PR after verification (base=<TARGET_BRANCH>) / Local convergence only, no push>
- Model Configuration: `<modelConfig returned by HOST batch, including _routing>`. Write verbatim into `taskMeta.modelConfig`. Across stages, run `export T3_MODEL_WORKFLOW="$(git rev-parse --git-dir)/t3-workflow-state.json"` to restore scope and explicit pins, re-resolve the panel before each new batch, and reuse the same receipt for the same batch and transport retries.

## Execution Flow
- <Medium/Large or Medium/High-Risk (3-stage same-thread `freshContext: true`; execute Stage 1 planning ONLY in this turn):>
  1. Resolve `t3-workflow-state.sh` and initialize worktree-private state (`stage: "stage1-planning"` and complete `taskMeta`).
  2. `HAS_TRELLIS=yes`: run `/t3-tri-plan` through Phase 6 `activated` (`FRESH=1`, `PHASE6_STATE=activated`, `NEXT_STAGE=done`; for planning-only authorization stop at `ready`); `HAS_TRELLIS=no`: produce an approved written design and acceptance plan.
  3. Commit planning artifacts separately to obtain `PLAN_COMMIT_SHA` and confirm a clean tree; after Trellis activation re-run `check-freshness` post-commit to confirm `FRESH=1 / activated / done`; `t3-workflow-state.sh patch` `taskDir`/`planDocRef` and `planCommitSha`; verify `check-stage-ready --for stage2` (`READY=1` required when implementation is authorized).
  4. Report back to the coordinator via `t3_thread_send(mode: "queue")` in English and **end this turn immediately into idle**, waiting for the Stage 2 `freshContext: true` handoff card.
- <Small & Low-Risk (single-stage direct; skip `/t3-tri-plan`, `/t3-tdd-adversarial`, `/t3-cr-loop`):>
  1. Implement directly and run all required tests/builds/lint, binding Completion Evidence to `VERIFIED_SHA == HEAD` (clean working tree). UI polish needs the evidence in `references/test-scope.md`, "Tests by risk class"; remove or rewrite the layout tests it makes obsolete in the same change. If a CR loop is requested later, run it with `CR_LOOP_TIER=ui-light`.
  2. When publish-authorized, confirm `origin/<TARGET_BRANCH>` exists (else record `publish-held` and report to coordinator), refresh and rebase + re-verify updating `VERIFIED_SHA` if target moved, then deliver per the PR Push & Verification Steps below.
  3. **NEVER auto-run `/t3-task-cleanup`**: keep workspace, warm `DerivedData`, simulators, and cleanup manifest intact for manual testing.

### PR Push & Verification Steps (Shared When Publish-Authorized)
- Exact-SHA push: `git push -u origin "${VERIFIED_SHA}:refs/heads/<task-branch>"`. A task with the visual gate pushes with `t3-visual-gate.py push` instead (`references/visual-gate.md`, section 6): `python3 -B "$PLUGIN_ROOT/scripts/t3-visual-gate.py" push --remote origin --commit "$VERIFIED_SHA" --branch <task-branch>`.
- Check existing PR (`pull_request_list` / `pull_request_read`): for a new PR on an exclusive checkout where local/upstream/remote refs all equal `VERIFIED_SHA`, use `pull_request_create` (otherwise `gh pr create --base <TARGET_BRANCH> --head <task-branch>`); before updating an existing PR, verify `repo`/`base`/`head` (if `base != <TARGET_BRANCH>`, fix via `gh pr edit --base` or report to coordinator); after create/update, read back to confirm `base` and `head == VERIFIED_SHA`.

## Workspace, Branch & Delivery Conventions
- Expected workspace: `<worktree | root: PATH | existing_worktree: PATH>`; branch `<task-branch>`, baseline `<BASE_REF>` @ `<EXPECTED_BASE_SHA>`; pre-existing dirty state: `<clean | manifest and isolation rules>`.
- **Startup Self-Check (mandatory before writing)**: verify path, branch, baseline, and dirty state; NEVER commit feature code directly on `<TARGET_BRANCH>` or push `<TARGET_BRANCH>`.
- **Build Cache Reuse & Test Entrypoint**: if using an isolated build/test output root (`--output-dir`, `-derivedDataPath`, etc.), get one path with `t3-flow.py build-root --platform <platform> --role <role>`, which creates and registers it ([build outputs](build-outputs.md)), and write this path literally into the command, reusing `ownership.buildOutputs[]` across all stages and CR rounds (**NEVER create per-round cold build directories**), retained until `/t3-task-cleanup`; if the repo provides a unified test runner / lock script, run verification through that runner and never bypass it.

## Completion Evidence (Required, Bound to Final HEAD SHA)
- [ ] <test commands, expected case IDs & results> / <per-ID TDD Red→Green proof> / <runtime evidence> / <build/lint/PR base+head SHA> / <pending cleanup manifest>

## Coordination, Language & Reporting Rules
1. **English-only inter-agent communication**: write ALL agent-to-agent messages, plans, designs, reviews, commit messages, PR bodies, escalations, and receipts in **English**. Only the coordinator interacts with the user (in the user's language).
2. NEVER call `t3_thread_launch` or `create_threads`; use `t3_thread_send(mode: "queue")` for routine reports and `mode: "auto"` for urgent blockers.
3. When T3 MCP tools are absent and `T3_ACP_MCP_NODE` is set: dispatch `delegate_task` via `scripts/t3-delegate-dispatch.sh` (NEVER pass `runtimeMode: "approval-required"`, omit it to inherit parent mode), and invoke other tools via `acp-mcp-call <tool_name> '<json>'`.
4. **Blocker / Circuit-Breaker / Risk / Decision Escalation Format (required two-part English structure)**:
   - **1. Business Impact Summary**: explain in plain product/user terms the real trigger, worst user-visible outcome, and business trade-offs across options (UX / data safety / compatibility / delivery pace) without substituting internal symbol names or class IDs for business explanation;
   - **2. Technical Evidence & Locations**: attach SHAs, `file:line`, class IDs (`Cn`), and verification evidence for coordinator verification and follow-up dispatch.
```

### B2. Stage 2 Implementation Handoff Card (Same `<TASK_THREAD_ID>`, `freshContext: true`)
> Before each handoff, re-resolve `HOST` per Coordinator Step 4, verify and configure while the task thread is idle, then send the new stage card.

```markdown
## Stage 2 — Implementation & Plan Calibration (Fresh Context, Same Thread & Worktree)
- **Branch & Baseline**: `TASK_BRANCH=<task-branch>` | `TARGET_BRANCH=<TARGET_BRANCH>` | `BASE_REF=<BASE_REF>` | `EXPECTED_BASE_SHA=<EXPECTED_BASE_SHA>` | `PLAN_COMMIT_SHA=<PLAN_COMMIT_SHA>`
- **State Recovery**: run `t3-workflow-state.sh show --summary` and `check-stage-ready --for stage2`; recover scope and explicit pins from `taskMeta.modelConfig._routing`, resolving each batch per TDD protocol.
- **Authorization & Coordinator**: implementation=`authorized` | publish=`<PR into TARGET_BRANCH / local-only>` | `COORDINATOR_THREAD_ID=<COORDINATOR_THREAD_ID>` | UI=`<path/constraints or none>`
- **Completion Evidence Checklist**: <list each item>

## Stage Steps (NEVER Run `/t3-cr-loop` in This Turn)
1. Read the locked Plan (`.trellis/tasks/<task>/{prd,design,implement}.md` + `*.jsonl` or `planDocRef`) and `t3-workflow-state.json`, patch `stage: "stage2-implementing"`; reuse any registered `ownership.buildOutputs[]` root (pin & register via `upsert-build-output` on first creation; never create cold build dirs) and prefer the repository test runner.
2. For TDD tasks run `/t3-tdd-adversarial` Steps 1–5.2 (persisting ownership & state via `t3-workflow-state.sh`); for TDD-exempt tasks record `workflowTier: "single-track"` + `tddExemptReason` + `upsert-simulator`/`upsert-build-output`, implement single-track, and verify.
3. Run **Step 5.2.5 Implementation-vs-Plan Calibration Gate**: verify code item-by-item against the locked Plan; if substantive drift exists, record `blocked-replan-required`, pause, and report to the coordinator in English using the B1 two-part format (**1. Business Impact Summary + 2. Technical Evidence & Locations**); once passing, commit cleanly, call `record-calibration`, and confirm `check-stage-ready --for stage3` → `READY=1`.
4. Report `IMPLEMENTED_SHA`, English calibration summary, and `STATE_FILE` via `t3_thread_send(mode: "queue")`, then **end this turn immediately into idle** awaiting the Stage 3 `freshContext: true` handoff card.
```

### B3. Stage 3 CR & PR Handoff Card (Same `<TASK_THREAD_ID>`, `freshContext: true`)

```markdown
## Stage 3 — Code Review (`/t3-cr-loop`) & PR Delivery (Fresh Context, Same Thread & Worktree)
- **Branch & Baseline**: `TASK_BRANCH=<task-branch>` | `TARGET_BRANCH=<TARGET_BRANCH>` | `BASE_REF=<BASE_REF>` | `EXPECTED_BASE_SHA=<EXPECTED_BASE_SHA>` | `IMPLEMENTED_SHA=<IMPLEMENTED_SHA>`
- **Read-Only Recovery Entry**: read ONLY the locked Plan + `t3-workflow-state.sh show` (restoring registered `ownership.buildOutputs[]` build root), verify `HEAD == IMPLEMENTED_SHA` and `check-stage-ready --for stage3`, then patch `stage: "stage3-cr-pr"`.
- **MODEL_CONFIG / Authorization**: re-resolve every round; run `export T3_MODEL_WORKFLOW="$(git rev-parse --git-dir)/t3-workflow-state.json"` before review | publish=`<PR / local-only>` | `COORDINATOR_THREAD_ID=<COORDINATOR_THREAD_ID>`

## Stage Steps
1. Run `/t3-cr-loop` with `EXPLICIT_BASE=<BASE_REF>` and `CR_LOOP_TIER=<high-risk|standard|ui-light>` (NEVER substitute `create_threads`/`t3_thread_launch` for `delegate_task`; use ACP fallback if tools are absent):
   - **PR Risk-Tier Presets**:
     - **High-risk data / sync / concurrency / transaction PR** (default `CR_LOOP_TIER=high-risk`): configured Council + full convergence (`ROUND_CAP=3`, `MAX_ROUNDS=8`, `RISK_PROMPT_ROUND=2`, `MAX_CYCLES=2`; from Round 2 onward, `P0=0 && P1=0 && P2>0` enters Step `4r` explicit sign-off and keeps `confirmation-full`).
     - **Standard product feature PR** (`CR_LOOP_TIER=standard` or `t3-cr-state.sh init --tier standard`): balanced tier (`ROUND_CAP=2`, `MAX_ROUNDS=6`, `RISK_PROMPT_ROUND=2`, preserving Council and safety floor; non-crash P2s converge early via Step `4r` from Round 2).
     - **Pure UI / animation / copy / localized interaction PR** (`CR_LOOP_TIER=ui-light` or `t3-cr-state.sh init --tier ui-light`): lightweight tier (`ROUND_CAP=2`, `MAX_ROUNDS=4`, `RISK_PROMPT_ROUND=2`; findings about tests alone are P3, other non-crash P2s converge early via Step `4r` from Round 2). Never for a PR with a core domain part (`references/test-scope.md`, "Tests by risk class").
   - **Boundary Injection & Dispute Adjudication**: read locked decisions, Non-Goals, and threat boundaries from the committed locked Plan (`prd.md` / `design.md` or `planDocRef`) and inject them via `--scope-brief` on `init`/`prepare`; if any round raises a clearly out-of-scope or over-engineered blocking finding, NEVER hack a heavy patch or silently ignore it — escalate via Step `4d` in English for explicit adjudication (`adjudicate-scope --user-confirmed`).
   - **Fix Routing**: `HOST` fixes localized small issues directly; P0/P1 core logic or `step-back` (preserving 5a) re-resolves and serially delegates to `BLUE` per TDD protocol (`isolation: "shared"`, `upsert-delegate`, auditing terminal state/HEAD/clean tree/scope).
   - **Tiered Testing & Cache Reuse (single authoritative policy in `t3-cr-loop` `review-protocol.md`)**: intermediate fix rounds (`5b`/`4s`) run minimal focused / module-boundary tests only; run task-scoped full verification once upon convergence in Step 8. Reuse registered `ownership.buildOutputs[]` build roots (never create per-round cold build dirs) and prefer the repository test runner.
   - **After Any Rebase**: patch remapped `planCommitSha`, TDD `contractSha`, and `postRedHead`/`postBlueHead` (`remapped` or `invalidated`) via `t3-workflow-state.sh patch`, check `compute-red-tree` (run Step 5.2 replay if changed), run focused verification, refresh `record-calibration`, and return to `stage3-cr-pr`.
2. **Common Delivery Gate & PR Publishing (never duplicate full verification on the same candidate SHA)**:
   - When publish-authorized: confirm `origin/<TARGET_BRANCH>` exists (else `publish-held`), verify `PR_TARGET_TIP` is ancestor of `LAST_REVIEWED_HEAD` and `REVIEWED_BASE_SHA == PR_MB` (otherwise rebase, patch remapped SHAs, and re-run `/t3-cr-loop` against `PR_TARGET_TIP`).
   - For TDD tasks check `compute-red-tree` (run Step 5.2 replay if changed); reuse `/t3-cr-loop` Step 8 full verification evidence passed on clean `VERIFIED_SHA == LAST_REVIEWED_HEAD` (fill only missing checks; any code fix MUST be committed and re-converged via `/t3-cr-loop` Step 3).
   - Whenever `HEAD` moved OR `planCalibration.verifiedTests` does not yet record final full-scope verification on `VERIFIED_SHA`, refresh `record-calibration` and confirm `check-stage-ready --for stage3` → `READY=1`.
   - Final live re-check right before push or `stage: "completed"`: clean tree, `HEAD == LAST_REVIEWED_HEAD == VERIFIED_SHA`, and re-fetch `origin/<TARGET_BRANCH>` to confirm exact coverage when publishing; then deliver per B1 PR Push & Verification Steps (or complete locally) and patch `crState` + `stage: "completed"`.
3. **NEVER auto-run `/t3-task-cleanup`**; retain warm `DerivedData`, simulators, and `t3-workflow-state.json`; report final SHA, PR, and full evidence in **English** via `t3_thread_send(mode: "queue")` (escalate any `4c`/`4r`/blocker using the B1 two-part English format: **1. Business Impact Summary + 2. Technical Evidence & Locations**).
```

### B4. Optional standalone recovery after context loss (No Coordinator)
- After Stage 1 commits `PLAN_COMMIT_SHA` and updates `t3-workflow-state.json`, instruct the user to run `/clear`, then continue with: `"Continue Stage 2 (read t3-workflow-state.json and the locked Plan to begin implementation)."`
- After Stage 2 records `record-calibration` + `READY=1`, instruct the user to run `/clear`, then continue with: `"Continue Stage 3 (read t3-workflow-state.json and the locked Plan to run /t3-cr-loop and PR delivery)."`

---

## Section C — Step 4 Cold Paths: Case B Approval, Wrap-Up/`settle` & Serialized `.trellis` Push

### C1. Case B — Planning-Only Pause (`implementationAuthorized: false`) → Later Approval
1. Present completed plan for approval in the user's language (do NOT send Stage 2 yet).
2. Once approved, send an English Stage 1 completion follow-up (`mode: "queue"`, WITHOUT `freshContext: true` yet) to the **same `<TASK_THREAD_ID>`**:
   - `HAS_TRELLIS=yes`: run `/t3-tri-plan` Phase 6 `activate-task` → commit `.trellis/` (`PLAN_COMMIT_SHA`) → re-run `check-freshness` AFTER commit (`FRESH=1 / activated / done`) → patch `t3-workflow-state.json` (`implementationAuthorized: true`, `taskDir`, `planCommitSha`) → verify `check-stage-ready --for stage2` (`READY=1`).
   - `HAS_TRELLIS=no`: commit approved plan if in-repo → patch `implementationAuthorized: true`, `planDocRef`, `planCommitSha` → verify clean tree & `check-stage-ready --for stage2` (`READY=1`).
3. Only after `READY=1` returns, proceed to Case A to send Stage 2 with `freshContext: true`.

### C2. On-Demand Wrap-Up & `settle` (NEVER Auto-Triggered on PR Open)
Only when explicitly instructed by the user (for a grouped task, `task.settle` through the Dispatcher replaces these steps, and a settle message of the embedded view follows Step 4 item 3 of the coordinator skill):
1. Send to `<TASK_THREAD_ID>` (`mode: "auto"`): `"Run /t3-task-cleanup now to clean this task's temporary files, child worktrees, merged temp branches, and session-exclusive simulators and DerivedData, then report git status, df -h ., and the cleanup receipt in English."`
2. Wait for the cleanup receipt (`git status` clean, zero active delegates, worktrees/temp branches/simulators/`DerivedData` handled).
3. Run `t3_thread_organize({ threadId: "<TASK_THREAD_ID>", action: "settle" })`. This path keeps the task's own worktree and branches. The user can delete them with `/t3-task-cleanup` in that thread ([cleanup targets](cleanup-targets.md)).
4. Do not ask for delivery feedback. It silently stays unknown, for an ungrouped task too. When the user later explicitly reports an outcome, record it as in the coordinator skill, Step 4 item 7. For an ungrouped task use `--coordinator "$COORDINATOR_THREAD_ID"` instead of `--group`.

### C3. Optional Coordinator-Serialized `.trellis` Push (Explicit User Authorization Only)
1. Never let task cards push `<TARGET_BRANCH>` directly; process reported artifact SHAs **one at a time**.
2. Refresh `origin/<TARGET_BRANCH>`, verify `REMOTE_TARGET_SHA` is ancestor of `<artifact-sha>`, audit **every commit** in the actual push range via `git log --name-status --no-renames "$REMOTE_TARGET_SHA..<artifact-sha>"` (ensuring zero unauthorized paths even if later deleted), push strictly with lease `git push --force-with-lease="refs/heads/<TARGET_BRANCH>:$REMOTE_TARGET_SHA" origin "<artifact-sha>:refs/heads/<TARGET_BRANCH>"`, and update `<EXPECTED_BASE_SHA>`.
