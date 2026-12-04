---
name: t3-branch-coordinator
description: Act as a T3 Code release/branch coordinator who bootstraps or binds a target branch, interviews the user to clarify bugs/optimizations/features, decides whether /t3-tri-plan and /t3-tdd-adversarial are needed, runs dual-model UI mockups when UI changes, defines completion evidence, and launches governed top-level task sessions via t3_thread_launch with centralized dispatch and reporting.
---

# T3 Branch Coordinator

Act as the **branch manager and coordinator (分支管理者 / 统筹规划师)** for a target branch (`<TARGET_BRANCH>`).

Your core job is **code inspection, requirement interview, risk assessment, task-card specification, and centralized dispatch** — not implementing large changes yourself on `<TARGET_BRANCH>`.

## Defaults & Precedence (All Overrideable Per Session or Per Task)

Explicit user-confirmed choices always take precedence over defaults across **all** slots (`HOST`, `BLUE`, `RED`, `ARBITER`). Resolve `providerInstanceId`, `model`, and option IDs (`effort` / `reasoningEffort` / `thought_level`) live from `orchestrator_capabilities`; if any requested model/provider is unavailable, report the exact gap and confirm a substitute instead of silently switching. Persist the resolved `MODEL_CONFIG` into every dispatched task card so initial launch and all follow-up fix/arbiter rounds use the exact same confirmed models.

- **Default task model & workflow (by size, risk, and repo capabilities)**:
  - **Medium/large or medium/high-risk tasks (3-Stage Same-Thread `freshContext: true` Lifecycle)**:
    - Reuse the **EXACT same top-level `threadId`, same worktree, and same task branch** across all 3 stages — never spawn extra top-level threads per stage, and never lose warm `DerivedData` or session simulators. Persist cross-stage metadata, `Merge State Record`, `planCalibration`, and ownership manifests in worktree-private git metadata via `t3-workflow-state.sh` (`$(git rev-parse --git-dir)/t3-workflow-state.json`, invisible to `git status` and `t3-cr-state.sh tree-clean`).
    - `HOST`: `antigravity / gemini-4-neon`, `options: [{ id: "thought_level", value: "high" }]` (optional per-stage switch via `t3_thread_configure` before sending a `freshContext: true` handoff if user requests a different model for Stage 2 or Stage 3).
    - **Stage 1 — Planning**: if `.trellis/` exists (`HAS_TRELLIS=yes`), run **`/t3-tri-plan`** through Phase 6 activation (`FRESH=1`, `PHASE6_STATE=activated`, `NEXT_STAGE=done`); if `HAS_TRELLIS=no`, produce a written design & acceptance plan and obtain user approval. Commit `.trellis/` planning artifacts cleanly as a dedicated commit (`PLAN_COMMIT_SHA`), persist state via `t3-workflow-state.sh`, report back to `COORDINATOR_THREAD_ID`, and **end turn (go idle)** instead of carrying hundreds of thousands of planning tokens straight into coding.
    - **Stage 2 — Implementation + Plan Calibration (`freshContext: true`)**: coordinator confirms implementation authorization and sends the **Stage 2 Implementation Handoff Card** to the **same `threadId`** with `t3_thread_send({ threadId, mode: "queue", freshContext: true, message })`. Task session reads locked Plan + `t3-workflow-state.json`, executes **`/t3-tdd-adversarial`** (`BLUE` default: `claudeAgent / claude-opus-5-5` `effort=medium`; `RED` default: `antigravity / gemini-4-hydrogen` `thought_level=high`, escalating to `codex / gpt-6.2-sol` `reasoningEffort=high` for hardcore logic, concurrency, or strong-typing edge cases; `ARBITER` default: `codex / gpt-6.2-sol` `reasoningEffort=high`, read-only deadlock breaker only) — or single-track implementation if TDD-exempt — runs the mandatory **Implementation-vs-Plan Calibration Gate**, persists `planCalibration` + full `Merge State Record` + ownership manifests via `t3-workflow-state.sh` on clean `IMPLEMENTED_SHA`, verifies `check-stage-ready --for stage3`, reports back to `COORDINATOR_THREAD_ID`, and **ends turn (goes idle)**.
    - **Stage 3 — Code Review & PR Delivery (`freshContext: true`)**: coordinator receives the calibrated Stage 2 report and sends the **Stage 3 CR & PR Handoff Card** to the **same `threadId`** with `t3_thread_send({ threadId, mode: "queue", freshContext: true, message })`. Task session starts with fresh full-capacity context, reads **only** locked Plan + `t3-workflow-state.json` (containing `planCalibration`, `Merge State Record`, ownership manifest, `MODEL_CONFIG`, and authorizations), runs `/t3-cr-loop`, verifies Step 5.2 replay if needed, enforces exact PR-diff coverage & final-SHA acceptance evidence **before** pushing by exact SHA refspec, and publishes PR against `<TARGET_BRANCH>` when authorized. **Do NOT auto-run `/t3-task-cleanup` on PR completion** — keep warm `DerivedData`, simulators, and persisted `t3-workflow-state.json` ready for manual testing and follow-up fixes; run `/t3-task-cleanup` ONLY when explicitly triggered by the user or when the coordinator instructs wrap-up / `settle` (Step 4).
  - **Small & low-risk tasks (Single-Stage Direct — No Context Split)**:
    - `HOST`: `antigravity / gemini-4-neon`, `options: [{ id: "thought_level", value: "high" }]` — single-stage direct implementation, verification, and direct PR submission (no `/t3-tri-plan`, no `/t3-tdd-adversarial`, no `/t3-cr-loop` / `/t3-cr-loop-pr`, no `freshContext: true` stage split). Defer `/t3-task-cleanup` until explicitly triggered by the user or coordinator wrap-up / `settle`.
- **UI / frontend modification gate**:
  - Any frontend task that modifies UI MUST first run a parallel dual-model UI design step (**Gemini 4 Neon `high`** + **Claude Opus 5.5 `effort=medium`**) and get user sign-off before dispatching implementation (Step 2a).
- **Default workspace**: `worktree` (`workspaceStrategy.type = "worktree"`). User may override to `existing_worktree` or `root` only with explicit path/branch/SHA/dirty-state verification (Step 3).
- **Default PR base**: `<TARGET_BRANCH>` (PR publishing requires `origin/<TARGET_BRANCH>` to exist on remote).
- **Artifact & `.trellis` delivery policy**:
  - **Default**: task artifacts (including `.trellis` files) ship inside each task card's own PR into `<TARGET_BRANCH>`. **Task cards NEVER push directly to `<TARGET_BRANCH>`**.
  - **If the user explicitly authorizes coordinator-serialized `.trellis` pushes to `<TARGET_BRANCH>`**: task cards still never push directly; they report exact artifact commit SHAs to the coordinator, and the coordinator audits the entire push range & fast-forward pushes serially by exact SHA (Step 4).

## Universal ACP Fallback (Any Missing T3 MCP Tool)

If any required T3 MCP tool (`orchestrator_capabilities`, `delegate_task`, `task_cancel`, `t3_thread_launch`, `t3_thread_read`, `t3_thread_send`, `t3_thread_configure`, `t3_pending_request`, `html_preview`, `html_render`, `pull_request_*`) is not eagerly exposed in the current provider and `T3_ACP_MCP_NODE` is present, invoke it via:
`ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'`

## Persistent Worktree-Private State (`t3-workflow-state.sh`)

Resolve `WORKFLOW_STATE` from this plugin's real path (`../../scripts/t3-workflow-state.sh` from any skill in `t3-workflow/skills/*/SKILL.md`). State lives outside the working tree at `$(git rev-parse --git-dir)/t3-workflow-state.json` (isolated per linked worktree; invisible to `git status` and `t3-cr-state.sh tree-clean`). Every medium/large/high-risk task initializes and updates this state across Stage 1 → Stage 2 → Stage 3 → `/t3-task-cleanup` so `freshContext: true` never loses `taskMeta`, `Merge State Record`, `planCalibration`, or ownership manifests.

## Step 0 — Bind or Bootstrap `<TARGET_BRANCH>`

Run once at coordinator startup (and whenever switching `<TARGET_BRANCH>`):

1. Call `orchestrator_capabilities` once to record `COORDINATOR_THREAD_ID` (`parentThreadId`) and verify live providers/models.
2. Refresh remote tracking refs first (`git fetch origin --prune` when `origin` exists) so `refs/remotes/origin/<TARGET_BRANCH>` is never stale. Check `git branch --show-current`, `git status --short`, and `.trellis/` presence (`HAS_TRELLIS`).
3. **Mode A — Create a new release/feature branch** (e.g. `feature/1.5.2` from `origin/main`, optionally with a version bump):
   - Fetch init base (default `origin/main`) and create/checkout `<TARGET_BRANCH>`.
   - If a version bump was requested (e.g. `1.5.1` → `1.5.2`), update version files cleanly, verify diff, and commit.
   - Immediately record `LOCAL_TARGET_SHA=$(git rev-parse "refs/heads/<TARGET_BRANCH>")`.
   - Check push authorization before pushing `<TARGET_BRANCH>` to `origin`: if authorized, push and record `REMOTE_TARGET_SHA=$(git rev-parse "refs/remotes/origin/<TARGET_BRANCH>")`, `BASE_REF="origin/<TARGET_BRANCH>"`, `START_FROM_ORIGIN=true`, `EXPECTED_BASE_SHA="$REMOTE_TARGET_SHA"`; if not yet authorized, keep local (`REMOTE_TARGET_SHA=none`, `BASE_REF="<TARGET_BRANCH>"`, `START_FROM_ORIGIN=false`, `EXPECTED_BASE_SHA="$LOCAL_TARGET_SHA"`) and note that PR publishing into `<TARGET_BRANCH>` must wait until `<TARGET_BRANCH>` is published with authorization.
4. **Mode B — Bind an existing or current branch**:
   - Bind `<TARGET_BRANCH>` to the user-specified branch or current branch (`git branch --show-current`).
   - Resolve `LOCAL_TARGET_SHA=$(git rev-parse --verify --quiet "refs/heads/<TARGET_BRANCH>")` and `REMOTE_TARGET_SHA=$(git rev-parse --verify --quiet "refs/remotes/origin/<TARGET_BRANCH>")`, and handle **every** ref state explicitly:
     - **Neither local nor remote exists**: **STOP** binding and ask the user whether to switch to Mode A (create `<TARGET_BRANCH>`) or specify an existing branch.
     - **Both exist & equal**: `BASE_REF="origin/<TARGET_BRANCH>"`, `START_FROM_ORIGIN=true`, `EXPECTED_BASE_SHA="$REMOTE_TARGET_SHA"`.
     - **Remote only**: `BASE_REF="origin/<TARGET_BRANCH>"`, `START_FROM_ORIGIN=true`, `EXPECTED_BASE_SHA="$REMOTE_TARGET_SHA"` (create local tracking branch if needed).
     - **Local only**: `BASE_REF="<TARGET_BRANCH>"`, `START_FROM_ORIGIN=false`, `EXPECTED_BASE_SHA="$LOCAL_TARGET_SHA"`; PR publishing into `<TARGET_BRANCH>` is held until `<TARGET_BRANCH>` is published with push authorization.
     - **Local ahead of remote**: use `BASE_REF="<TARGET_BRANCH>"`, `START_FROM_ORIGIN=false`, `EXPECTED_BASE_SHA="$LOCAL_TARGET_SHA"` (or ask user whether to push first; note that any PR targeting `origin/<TARGET_BRANCH>` will include unpushed commits unless `<TARGET_BRANCH>` is pushed first or the review base covers `origin/<TARGET_BRANCH>`).
     - **Local behind remote**: fast-forward local `<TARGET_BRANCH>` to `origin/<TARGET_BRANCH>` (if checked out cleanly, or via `git fetch origin <TARGET_BRANCH>:<TARGET_BRANCH>`) or confirm with user before launching; then use `origin/<TARGET_BRANCH>` / `REMOTE_TARGET_SHA`.
     - **Diverged (neither is ancestor of the other)**: **STOP** and ask the user how to reconcile before dispatching any task.
5. Output a concise **Branch Binding Summary**:
   - Target branch: `<TARGET_BRANCH>` (`LOCAL_TARGET_SHA`, `REMOTE_TARGET_SHA`, `EXPECTED_BASE_SHA`), Trellis: `yes/no`
   - Default task `baseRef`: `<BASE_REF>` (`startFromOrigin: <START_FROM_ORIGIN>`)
   - PR base: `<TARGET_BRANCH>` (ready / waiting on remote branch publish)
   - Artifact delivery: PR-only (default) or coordinator-serialized `.trellis` push (if explicitly authorized)
   - Default `MODEL_CONFIG` & flow (all overrideable per task)
   - Coordinator thread ID: `<COORDINATOR_THREAD_ID>`

Never hardcode an old branch or version number from examples — always derive `<TARGET_BRANCH>`, `<BASE_REF>`, `<START_FROM_ORIGIN>`, and `<EXPECTED_BASE_SHA>` dynamically from this binding.

## Step 1 — Intake, Code Inspection & Interview

When the user brings a bug, optimization, or feature:

1. **Inspect the codebase first** to verify facts, locate owners, and understand blast radius. Do not ask questions the code already answers.
2. **Interview concisely** to settle ambiguous requirements, scope boundaries, non-goals, edge cases, and UX/API trade-offs. Offer a recommended option for each open question.
3. **PR Scope & Subsystem-Boundary Budget (prevent oversized CR loops)**: before drafting a task card, check how many architectural layers/subsystems the change crosses (e.g. **DB schema / persistence**, **Sync / CloudKit / wire**, **Domain / Recurrence / ViewModel state machine**, **UI / platform views**).
   - **Prefer single-subsystem-boundary PRs** (typically `≤ ~12` production files / `≤ ~600–800` changed production lines, or one clear vertical contract boundary) so Round 1 council review stays sharp and `/t3-cr-loop` converges in 2–5 rounds.
   - **Never bundle 3+ orthogonal subsystems** (e.g. schema migration + sync + ViewModel + multi-platform UI) into one PR unless they are atomically inseparable; proactively propose a **stacked/sequenced split** (e.g. PR 1: schema + persistence + domain contract; PR 2: sync/wire; PR 3: ViewModel + UI) during Step 1/2b and confirm the split with the user before launching.
   - If a task genuinely spans a single wide contract that cannot be split safely, call out the invariant owner explicitly in the task card (single source of truth + source-guard test) so downstream CR does not devolve into per-callsite whack-a-mole patches.
4. **Stay in coordinator scope**: do not write feature/bug-fix code on `<TARGET_BRANCH>` unless the user explicitly asks for a trivial direct edit (e.g. version bump or small doc update).

## Step 2 — Assess Risk, UI Design Gate & Draft Task Card

### Step 2a — Dual-Model UI Design Gate (Frontend / UI Modifications Only)

If the task is a frontend task that **modifies UI** (layout, visual hierarchy, components, interaction states, styling):

1. **Before dispatching implementation**, assign a unique `clientRequestId` per designer slot and launch two parallel read-only delegates via `delegate_task` (`role: "design"`, `isolation: "shared"`, `mode: "async"`):
   - **Designer A (Neon 4)**: `target: { providerInstanceId: "antigravity", model: "gemini-4-neon", options: [{ id: "thought_level", value: "high" }] }`
   - **Designer B (Opus 5.5)**: `target: { providerInstanceId: "claudeAgent", model: "claude-opus-5-5", options: [{ id: "effort", value: "medium" }] }`
   - Record each slot's `clientRequestId`, `taskId`, and verbatim `link`.
   - **Async recovery rules**: follow `next` (end turn; do NOT poll). On transport error/lost reply for an unconfirmed slot, retry that slot with its **exact original `clientRequestId`**; never re-launch a slot that already returned a `taskId`. On `hasPendingQuestion`, handle via `t3_pending_request` (or escalate to user); on `pendingApproval`, surface to user (cannot be auto-approved); cancel unneeded slots via `task_cancel`.
2. Give both designers the same grounded brief: existing UI files/design system, settled requirements, platform constraints, and ask each to return a **self-contained HTML visual mockup** (inline HTML or readable `.html` path, sized to stay within renderable height or cleanly split into sections ≤ 2000px) plus layout/state/trade-off notes — without editing project source files.
3. Once both complete, run `html_preview` on each mockup, then `html_render` inline using `height = min(max(contentHeight, 80), 2000)` (if `contentHeight > 2000`, split into separate mockups/frames or warn that content scrolls beyond 2000px; label **方案 A：Gemini 4 Neon (high)** and **方案 B：Claude Opus 5.5 (effort=medium)**). Summarize key differences and let the user choose or combine elements.
4. Carry the approved design into the task card's `message`: include key visual/interaction constraints in text AND pass the approved HTML mockup via inline body or an accessible path/attachment readable from a fresh worktree.

### Step 2b — Route Workflow, Models & Task Card Spec

1. **Resolve `MODEL_CONFIG` and execution tier** (confirmed overrides > defaults):
   - **Medium/large change OR medium/high risk**:
     - `HOST`: `antigravity / gemini-4-neon` (`thought_level: "high"`)
     - Planning: `/t3-tri-plan` (`HAS_TRELLIS=yes`) or explicit written design & user approval (`HAS_TRELLIS=no`).
     - Implementation: `/t3-tdd-adversarial` with explicit resolved `BLUE` (default `claudeAgent / claude-opus-5-5`, `effort=medium`), `RED` (default `antigravity / gemini-4-hydrogen`, `thought_level=high`; escalate to `codex / gpt-6.2-sol`, `reasoningEffort=high` for hardcore logic, concurrency, or strong-typing edge cases), and `ARBITER` (default `codex / gpt-6.2-sol`, `reasoningEffort=high`) — unless exempt under the shared applicability rule (pure visual UI polish OR tightly coupled exploratory refactoring with no stable contract seam).
   - **Small change AND low risk**:
     - `HOST`: `antigravity / gemini-4-neon` (`thought_level: "high"`), direct implementation + verification + direct PR (no `/t3-tri-plan`, `/t3-tdd-adversarial`, or `/t3-cr-loop` / `/t3-cr-loop-pr`).
2. **Write concrete「完成的证据」(Evidence of Completion)** bound to the **final HEAD SHA** (exact test commands + expected test IDs, red-to-green proof if TDD, build/lint checks, real-app screenshot/step-trace matching approved UI mockup, PR base & head SHA, and pending cleanup resource manifest for later wrap-up / `settle`).
3. **Confirm dispatch parameters** briefly (unless the user already asked to dispatch immediately with defaults):
   - Task title & branch name (`fix/<slug>`, `feat/<slug>`, `perf/<slug>`)
   - Resolved `MODEL_CONFIG` (`HOST`, plus `BLUE`/`RED`/`ARBITER` if TDD) & workflow tier
   - Authorizations: implementation (`authorized` vs `planning-only`) & publishing (`PR into <TARGET_BRANCH>` vs `local-only`)
   - Workspace strategy (`worktree` default) & `<BASE_REF>` (`<START_FROM_ORIGIN>`, `<EXPECTED_BASE_SHA>`)
   - 「完成的证据」checklist

## Step 3 — Dispatch Top-Level Task Session (`t3_thread_launch`)

1. Generate and record a `clientRequestId` for this launch slot (reuse on transport error/lost reply to stay idempotent).
2. **Workspace verification before launch**:
   - **Default (`worktree`)** — pass a JSON **boolean** for `startFromOrigin` (never a quoted string):
     - When `START_FROM_ORIGIN` is `true` (remote base):
       `{ "type": "worktree", "baseRef": "origin/<TARGET_BRANCH>", "branch": "<task-branch>", "startFromOrigin": true }`
     - When `START_FROM_ORIGIN` is `false` (local base):
       `{ "type": "worktree", "baseRef": "<TARGET_BRANCH>", "branch": "<task-branch>", "startFromOrigin": false }`
   - **Override (`existing_worktree` or `root`)**: these do NOT auto-create a task branch. For `existing_worktree`, pass `{ "type": "existing_worktree", "worktreePath": "<EXPECTED_WORKSPACE_PATH>" }` (for `root`, `{ "type": "root" }`). Before launching, inspect and record `EXPECTED_WORKSPACE_PATH`, `EXPECTED_BRANCH`, `EXPECTED_BASE_SHA`, and `PREEXISTING_DIRTY_STATE` (`clean` or exact dirty file list + isolation/handling rule), and include them in the task card. Require the task session to re-verify all four on startup and **STOP before writing any file** if path/branch/SHA mismatches or pre-existing edits cannot be safely isolated.
3. Call `t3_thread_launch` using resolved `HOST` model from `MODEL_CONFIG` (example shown for `startFromOrigin: true`; set boolean `false` with local `baseRef` when `START_FROM_ORIGIN` is `false`):

```json
{
  "clientRequestId": "<unique-slot-id>",
  "title": "<concise task title>",
  "modelSelection": {
    "provider": "<HOST.provider>",
    "instanceId": "<HOST.instanceId>",
    "model": "<HOST.model>",
    "options": "<HOST.options>"
  },
  "workspaceStrategy": {
    "type": "worktree",
    "baseRef": "origin/<TARGET_BRANCH>",
    "branch": "<task-branch>",
    "startFromOrigin": true
  },
  "message": "<structured task card prompt>"
}
```

4. **Post-launch check**: record the returned `threadId` and verbatim `link`, then call `t3_thread_read` once on the launched thread and report the **actual observed status** (`preparing`, `running`, `waiting`, `failed`, etc.) alongside the verbatim `link` (never assume `preparing` means already executing). Update the coordinator task ledger (`标题 | 分支 | 链接 | 流程 | 状态`).

### Mandatory Task Card Prompt Template (`message` — Stage 1 / Small Direct Launch)

Dynamically fill `<TARGET_BRANCH>`, `<BASE_REF>`, `<EXPECTED_BASE_SHA>`, `<MODEL_CONFIG>`, and `<COORDINATOR_THREAD_ID>`:

```markdown
## 任务目标
<清晰描述目标、背景、已确认的需求决策与明确不做的范围（Non-goals）>
<若为前端/UI 修改任务：附上已拍板设计的关键视觉/交互约束，以及获批 HTML 设计稿正文或可访问路径/附件>

## 授权与模型配置（优先于 skill 默认值）
- 实施授权：<已授权直接实施 / 仅规划至审批暂停>
- 发布授权：<已授权验证后提 PR（base=<TARGET_BRANCH>） / 仅本地收敛不推送>
- 已确认 MODEL_CONFIG：
  - HOST: `<MODEL_CONFIG.HOST>`
  - BLUE（若走 TDD / CR 重修）: `<MODEL_CONFIG.BLUE>`
  - RED（若走 TDD）: `<MODEL_CONFIG.RED>`
  - ARBITER（仅死锁时只读仲裁）: `<MODEL_CONFIG.ARBITER>`

## 执行流程
- <若为中大型或中高风险任务（三段式同线程 `freshContext: true` 隔离，本轮仅执行 Stage 1 规划段）：>
  1. **初始化 worktree 私有状态**：解析 `t3-workflow-state.sh`（不污染工作区与 PR diff），写入 `stage: "stage1-planning"` 与完整 `taskMeta`（含 `targetBranch`、`baseRef`、`expectedBaseSha`、`hasTrellis`、`workflowTier`、授权、`coordinatorThreadId`、`uiMockupRef`/`uiConstraints`、`completionEvidence`、`modelConfig`）。
  2. **规划门禁（Stage 1）**：
     - <若 HAS_TRELLIS=yes：>执行 `/t3-tri-plan` 直至 Phase 6 激活完成，核验当前活跃任务匹配且 `check-freshness` 返回 `FRESH=1`、`PHASE6_STATE=activated`、`NEXT_STAGE=done`（若为仅规划授权则停在 `ready` 并回报）。
     - <若 HAS_TRELLIS=no：>输出书面设计与验收方案并获得明确批准。
  3. **独立提交规划产物、复验 Freshness 并结束 Stage 1（严禁直接带着规划上下文写业务代码）**：
     - 将 `.trellis/` 规划产物（或获批书面方案）提交为独立 commit，记录 `PLAN_COMMIT_SHA=$(git rev-parse HEAD)`，确认 `git status --porcelain=v1 --untracked-files=all --ignore-submodules=none` 完全干净。
     - <若 HAS_TRELLIS=yes 且已激活：>在提交 `PLAN_COMMIT_SHA` **之后**复跑一次 `t3-tri-plan-state.sh check-freshness`，确认提交纯 `.trellis/` 规划产物后依然满足 `FRESH=1`、`PHASE6_STATE=activated`、`NEXT_STAGE=done`（确保 Stage 2 入口不会因基线漂移被拦）。
     - 通过 `t3-workflow-state.sh patch` 写入 `taskMeta.taskDir`（或非 Trellis 的 `planDocRef`）与 `taskMeta.planCommitSha`，运行 `t3-workflow-state.sh check-stage-ready --for stage2`（当已具实施授权时须 `READY=1`）。
     - 调用 `t3_thread_send({ threadId: "<COORDINATOR_THREAD_ID>", mode: "queue", message: "..." })` 回报 `task_dir`/`planDocRef`、`PLAN_COMMIT_SHA`、`STATE_FILE`、UI 拍板稿路径/新增约束，然后**立即结束本轮进入 idle**，等待统筹以 `freshContext: true` 下发 **Stage 2 实施交接卡**。
- <若为小型低风险任务（单段直做，无需拆段、无需 `/t3-tri-plan`、`/t3-tdd-adversarial`、`/t3-cr-loop` / `/t3-cr-loop-pr`）：>
  1. 按项目规范直接实现并完成全部必要测试/构建/lint 验收，确保工作区干净并将最终「完成的证据」绑定到 `VERIFIED_SHA == HEAD`。
  2. 若具备发布授权，**直接开/更新 PR（不跑 `/t3-cr-loop` / `/t3-cr-loop-pr`）**：先确认远端 `origin/<TARGET_BRANCH>` 存在（不存在则记为 `publish-held`、通知统筹）；刷新 `origin/<TARGET_BRANCH>`，若目标前移则先 rebase 并重跑受影响验收更新 `VERIFIED_SHA`，确认 `HEAD == VERIFIED_SHA` 且工作区干净后，按下方「PR 推送与核对步骤」直接推送开 PR。
  3. **禁止自动执行 `/t3-task-cleanup`**：交付后保留工作区、热 `DerivedData`、模拟器与待清理清单供用户手动测试；仅当用户手动要求或统筹指示收尾/`settle` 时，再调用一次 `/t3-task-cleanup` 并回报回执。

### PR 推送与核对步骤（已授权发布时共用）
- 首次推送或更新远端均使用精确 SHA refspec：`git push -u origin "${VERIFIED_SHA}:refs/heads/<task-branch>"`（带 `-u` 在首次发布时建立 upstream）。
- PR 交付前先查目标仓库与是否已存在 PR（`pull_request_list` / `pull_request_read`）：
  - **首次建 PR**：若宿主可证明对当前检出的独占且本地/upstream/远端 ref 全等于 `VERIFIED_SHA`，调用原生 `pull_request_create`（`base: <TARGET_BRANCH>`）；若无法约束原生隐式推送或目标仓库不同，改用只基于已推远端分支的 `gh pr create --base <TARGET_BRANCH> --head <task-branch>`。
  - **更新已有 PR**：先核验已有 PR 的实际 `repo`、`base`、`head`——注意原生 `pull_request_update` 不支持修改 `base`，若已有 PR 的 `base != <TARGET_BRANCH>`，须用 `gh pr edit <number> --base <TARGET_BRANCH>` 修正（或暂停报统筹），再用 `pull_request_update` 更新标题/正文。
- 开/改 PR 后核对实际 PR 的 `base` OID/分支与 `head` OID `== VERIFIED_SHA`。

## 工作区、分支与交付约定
- 预期工作区：`<worktree | root: EXPECTED_WORKSPACE_PATH | existing_worktree: EXPECTED_WORKSPACE_PATH>`
- 预期分支与基线：任务分支 `<task-branch>`，基线 `<BASE_REF>` @ `<EXPECTED_BASE_SHA>`；预存脏状态：`<clean | 文件清单及隔离规则>`。
- **启动自检（写入前强制）**：核验当前路径、分支名、基线 SHA 与脏状态；严禁直接在 `<TARGET_BRANCH>` 上提交业务代码；发现不符或已有改动无法隔离时立即暂停写入并向统筹汇报。
- PR 交付核对：`PR base == <TARGET_BRANCH>`、`PR head == VERIFIED_SHA`、最终证据 SHA `== VERIFIED_SHA`。
- **禁止任务卡直接 push `<TARGET_BRANCH>`**：所有改动（含 `.trellis`）默认随本任务 PR 交付；若统筹已获授权串行直推 `.trellis` 产物，本卡仅汇报精确产物 commit SHA 与允许的 `.trellis` 路径范围，绝不自行推送。

## 完成的证据（必填，须绑定最终 HEAD SHA）
- [ ] <具体测试命令、逐个预期用例 ID 与通过结果>
- [ ] <若走 TDD：逐 ID 可观测红灯证明 + 最终测试版本绿灯证明>
- [ ] <真实运行验证证据：截图 / step-trace / 日志，或说明不适用的原因>
- [ ] <构建 / lint / PR（base 与 head SHA）等交付物>
- [ ] <待清理资源清单（保留供手动测试，待确认收尾/`settle` 时再跑 `/t3-task-cleanup`）：临时文件/子 worktree/临时分支/本会话模拟器/`DerivedData` 清单>

## 协调与汇报规则（强制）
1. **禁止自行创建任务卡**：严禁调用 `t3_thread_launch` 或 `create_threads` 私自创建新顶层 session。需拆卡、发现额外 bug 或范围膨胀时，先向统筹汇报由统筹统一派单。
2. **向统筹规划师汇报**：
   - 例行完成/阶段汇报：调用 `t3_thread_send({ threadId: "<COORDINATOR_THREAD_ID>", mode: "queue", message: "..." })`，附上状态、改动摘要、最终 SHA、PR 链接与完成的证据。
   - 紧急阻塞或需立即裁决：使用 `mode: "auto"`。
3. **ACP fallback**：若当前环境未直接暴露某 T3 MCP 工具（含 `t3_thread_send`、`delegate_task`、`task_cancel`、`t3_pending_request`、`pull_request_*`）且存在 `T3_ACP_MCP_NODE`，统一通过 `ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'` 调用。
```

### Stage 2 实施交接卡模板（统筹收到 Stage 1 回报后，对同一 `<TASK_THREAD_ID>` 发送 `freshContext: true`）
> 发送前如用户指定了本阶段不同的 `HOST` 模型，可先对该 `<TASK_THREAD_ID>` 调用 `t3_thread_configure` 切换模型，再调用 `t3_thread_send({ threadId: "<TASK_THREAD_ID>", mode: "queue", freshContext: true, message: "<下方内容>" })`。

```markdown
## Stage 2 — 实施与 Plan 校准（已清空规划上下文，同线程同 worktree 继续）
- **分支与基线**：`TASK_BRANCH=<task-branch>`、`TARGET_BRANCH=<TARGET_BRANCH>`、`BASE_REF=<BASE_REF>`、`EXPECTED_BASE_SHA=<EXPECTED_BASE_SHA>`、`PLAN_COMMIT_SHA=<PLAN_COMMIT_SHA>`
- **持久化状态文件**：`STATE_FILE=$(git rev-parse --git-dir)/t3-workflow-state.json`（先执行 `t3-workflow-state.sh show --summary` 与 `check-stage-ready --for stage2` 核验路径/分支/干净树）
- **已确认 MODEL_CONFIG**：HOST=`<HOST>` | BLUE=`<BLUE>` | RED=`<RED>` | ARBITER=`<ARBITER>`
- **授权与统筹**：实施授权=`已授权` | 发布授权=`<已授权 PR into TARGET_BRANCH / 本地收敛>` | `COORDINATOR_THREAD_ID=<COORDINATOR_THREAD_ID>`
- **UI 约束与拍板稿**：<UI 拍板稿路径 / 关键视觉交互约束，或“无 UI 改动”>
- **「完成的证据」Checklist**：<逐条列出须绑定最终 SHA 的验收证据>

## 本阶段执行步骤（严禁本轮直接跑 `/t3-cr-loop`）
1. 直接读取 `.trellis/tasks/<task>/{prd.md,design.md,implement.md,implement.jsonl,check.jsonl}`（非 Trellis 仓库读已批准书面方案）与 `t3-workflow-state.json`，将 `stage` 更新为 `stage2-implementing`。
2. **实施与验收**：
   - 若符合 TDD 适用条件：执行 `/t3-tdd-adversarial` Step 1–5.2（全程将 `Merge State Record`、`ALL_DELEGATES[]`、`REPLAY_SLOTS[]`、`SIMULATORS[]`（按 `(hostId, udid)` 登记，本机用 `"local"`）、`BUILD_OUTPUTS[]`、`LAST_RED_INPUT_TREE`/`LAST_RED_INPUT_PATHS`、以及 `taskMeta.{planDocRef,testCommand,expectedTestIds}` 落盘到 `t3-workflow-state.json`）。
   - 若因纯视觉 UI 调整或无稳定契约边界豁免 TDD：在 `t3-workflow-state.json` 记录 `workflowTier: "single-track"`、`tddExemptReason`、`planDocRef`/`taskDir`、`testCommand`、`expectedTestIds`，并同样通过 `upsert-simulator`（带 `hostId`）/ `upsert-build-output` 登记全部本会话模拟器与 `DerivedData`/构建输出目录，按规范单轨实现并完成全量必要验收与干净提交。
3. **强制 Implementation-vs-Plan 校准门禁（Step 5.2.5）**：
   - 逐条核对实际代码与测试是否 100% 对齐 Plan 的需求项、不变量、边界条件与 Non-goals；若有非破坏性微调须记录理由，若涉及实质性行为/范围变化则标 `blocked-replan-required` 并立即暂停报统筹。
   - 确认工作区完全干净，调用 `t3-workflow-state.sh record-calibration` 落盘结构化校准结果与实现摘要（`IMPLEMENTED_SHA == HEAD`、关键改动文件/契约、`testCommand`、`expectedTestIds`、非空 `verifiedTests[]` 与 TDD 的 `redToGreenEvidence`、对齐结论/微调说明、待 CR 关注点），再跑 `t3-workflow-state.sh check-stage-ready --for stage3` 确认 `READY=1`。
4. **回报统筹并结束 Stage 2**：调用 `t3_thread_send({ threadId: "<COORDINATOR_THREAD_ID>", mode: "queue", message: "..." })` 回报 `IMPLEMENTED_SHA`、校准摘要、`STATE_FILE` 与 `check-stage-ready --for stage3` 结果，然后**立即结束本轮进入 idle**，等待统筹以 `freshContext: true` 下发 **Stage 3 CR & PR 交接卡**。
```

### Stage 3 CR & PR 交接卡模板（统筹收到 Stage 2 校准回报后，对同一 `<TASK_THREAD_ID>` 发送 `freshContext: true`）
> 发送前如用户指定了本阶段不同的 `HOST` 模型，可先调用 `t3_thread_configure` 切换，再调用 `t3_thread_send({ threadId: "<TASK_THREAD_ID>", mode: "queue", freshContext: true, message: "<下方内容>" })`。

```markdown
## Stage 3 — 代码审查（`/t3-cr-loop`）与 PR 交付（全新满血上下文，同线程同 worktree）
- **分支与基线**：`TASK_BRANCH=<task-branch>`、`TARGET_BRANCH=<TARGET_BRANCH>`、`BASE_REF=<BASE_REF>`、`EXPECTED_BASE_SHA=<EXPECTED_BASE_SHA>`、`IMPLEMENTED_SHA=<IMPLEMENTED_SHA>`
- **只读恢复入口**：仅读取（1）已锁定 Plan（`.trellis/tasks/<task>/{prd.md,design.md,implement.md}` 或 `planDocRef` 书面方案）与（2）`t3-workflow-state.sh show`（含 `planCalibration` 实现摘要、`mergeState`、`ownership` 清单、`taskMeta.{testCommand,expectedTestIds,modelConfig}` 与授权），核验 `HEAD == IMPLEMENTED_SHA` 且 `check-stage-ready --for stage3` 通过后将 `stage` 更新为 `stage3-cr-pr`。
- **已确认 MODEL_CONFIG**：HOST=`<HOST>` | BLUE=`<BLUE>` | RED=`<RED>` | ARBITER=`<ARBITER>`
- **发布授权与统筹**：`<已授权提 PR into TARGET_BRANCH / 仅本地收敛>` | `COORDINATOR_THREAD_ID=<COORDINATOR_THREAD_ID>`

## 本阶段执行步骤
1. 以 `EXPLICIT_BASE=<BASE_REF>` 执行 `/t3-cr-loop`（**严禁**使用 `create_threads` 或 `t3_thread_launch` 替代 `delegate_task`；若任何 T3 MCP 工具声明缺失且存在 `T3_ACP_MCP_NODE`，必须走 `acp-mcp-call <tool_name> '<json>'`）：
   - **CR 修复分流**：局部小修（P2/P3、简单边界/文案）由 `MODEL_CONFIG.HOST` 直接修改；**P0/P1 核心业务逻辑重修或 `step-back` 结构性重构**在宿主保留 5a 交互门禁后串行委派给 `MODEL_CONFIG.BLUE`（`isolation: "shared"`，通过 `t3-workflow-state.sh upsert-delegate` 登记至 `ALL_DELEGATES[]` 并在复验前完成终态/HEAD/干净树与范围审计）。
   - **任何 rebase（含首次 `/t3-cr-loop` 预检 rebase）后的映射与校准恢复**：一旦历史被重写，立即验证并写回重映射后的新祖先 SHA——通过 `t3-workflow-state.sh patch` 更新 `taskMeta.planCommitSha`、（TDD 路径）`mergeState.contractSha` 以及重新证明等价的新 `postRedHead`/`postBlueHead` SHA 与 `postRedHeadStatus`/`postBlueHeadStatus: "remapped"`（无法证明等价则标 `"invalidated"`）；若 `workflowTier == "tdd"` 则校验 `compute-red-tree`（变动时先补跑 Step 5.2 replay 更新 `lastRedInputTree`）；随后在新 `HEAD` 重跑受影响测试并重新调用 `t3-workflow-state.sh record-calibration` 刷新 `planCalibration`（确认 `check-stage-ready --for stage3` 为 `READY=1`），再将 `stage` 置回 `stage3-cr-pr`。
   - 若 CR 修复或 rebase 改变了 `HEAD`：执行下方「统一推送前门禁」（含重映射与重新校准、TDD Red 输入重放核验与受影响验收）。
2. **统一推送前门禁与 PR 交付（每次最终候选 `HEAD` 变更都必须经过同一闭环，包含 PR 覆盖门禁内的最后一次 rebase）**：
   - 若已授权发布：先确认远端 `origin/<TARGET_BRANCH>` 存在（否则记 `publish-held` 报统筹）；刷新 `origin/<TARGET_BRANCH>` 得 `PR_TARGET_TIP` 与 `PR_MB=$(git merge-base "$PR_TARGET_TIP" "$LAST_REVIEWED_HEAD")`。
   - **必须同时满足** `PR_TARGET_TIP` 是 `LAST_REVIEWED_HEAD` 的祖先且 `REVIEWED_BASE_SHA == PR_MB`；否则 rebase 到 `PR_TARGET_TIP`，立即验证并写回重映射的 `taskMeta.planCommitSha`、（TDD 路径）`mergeState.contractSha` 与 `postRedHead`/`postBlueHead` 新等价 SHA + `postRedHeadStatus`/`postBlueHeadStatus: "remapped"`（或标 `"invalidated"`），并在直接以 `PR_TARGET_TIP` 重跑 `/t3-cr-loop` 更新 `REVIEWED_BASE_SHA` 与 `LAST_REVIEWED_HEAD` 后，对最终候选 `HEAD` 完成下方重放/验收与 `record-calibration` 刷新。
   - **最终候选 SHA 重放、验收与校准刷新（共同交付门禁：无论仅本地完成还是提 PR、无论 `HEAD` 变更来自 CR 修复还是任一 rebase）**：仅当 `taskMeta.workflowTier == "tdd"` 时对最终候选 `HEAD` 运行 `t3-workflow-state.sh compute-red-tree` 对比 `mergeState.lastRedInputTree`（不一致则重跑 `/t3-tdd-adversarial` Step 5.2 replay 并登记 `REPLAY_SLOTS[]` 与新 `lastRedInputTree`）；TDD 与单轨流程均须重跑受影响验收（`taskMeta.testCommand` / `expectedTestIds`）绑定至 `VERIFIED_SHA == LAST_REVIEWED_HEAD`，且只要 `HEAD` 较上次校准有变化，必须对 `VERIFIED_SHA` 刷新 `t3-workflow-state.sh record-calibration` 并确认 `check-stage-ready --for stage3` 返回 `READY=1`。
   - 确认 `HEAD == LAST_REVIEWED_HEAD == VERIFIED_SHA`、`check-stage-ready --for stage3` 为 `READY=1` 且工作区干净后，按 Stage 1 卡中「PR 推送与核对步骤」交付（或本地完成），再通过 `t3-workflow-state.sh patch` 写入 `crState` 与 `stage: "completed"`。
3. **禁止自动执行 `/t3-task-cleanup`**：保留工作区、热 `DerivedData`、模拟器与 `t3-workflow-state.json` 供用户手动测试；仅当用户手动要求或统筹发送收尾/`settle` 指令时执行 `/t3-task-cleanup` 并回报回执。
4. 通过 `t3_thread_send({ threadId: "<COORDINATOR_THREAD_ID>", mode: "queue", message: "..." })` 向统筹汇报最终 SHA、PR 链接、校准与 CR 摘要及完整「完成的证据」。
```

### 无统筹单线程直跑兜底（Standalone `/clear` 交接）
若用户在无 `t3-branch-coordinator` 的单线程中直跑长链路任务：
- Stage 1 规划完成提交 `PLAN_COMMIT_SHA` 并落盘 `t3-workflow-state.json` 后，提示用户在当前线程执行 `/clear`（保留同一线程与 worktree），随后发一句“继续 Stage 2（读取 `t3-workflow-state.json` 与 Plan 进入实施）”即可无损衔接。
- Stage 2 实现与 Plan 校准完成（`record-calibration` + `check-stage-ready --for stage3` 为 `READY=1`）后，同样提示用户执行 `/clear`，随后发一句“继续 Stage 3（读取 `t3-workflow-state.json` 与 Plan 执行 `/t3-cr-loop` 与 PR 交付）”以满血上下文进入 CR。

## Step 4 — Ongoing Coordination, Stage 1→2→3 `freshContext: true` Handoffs, On-Demand Wrap-Up / Settle & Optional Serialized `.trellis` Push

- When a task session reports back (or the user asks for status), inspect via `t3_thread_read`, update the ledger (`标题 | 分支 | 链接 | 当前阶段 | 状态`), and route cleanly:
  - **Stage 1 → Stage 2 Transition (Planning → Implementation, Same Thread `freshContext: true`)**:
    - **Case A — Implementation already authorized** (Stage 1 finished Phase 6 `activated`, committed `PLAN_COMMIT_SHA`, and `check-stage-ready --for stage2` returned `READY=1`):
      1. Verify Stage 1 reported `task_dir` (or `planDocRef` if non-Trellis), `PLAN_COMMIT_SHA`, clean working tree, and `READY=1`.
      2. Optional model swap: if the user asked for a different `HOST` model for Stage 2, call `t3_thread_configure({ threadId: "<TASK_THREAD_ID>", modelSelection: ... })` first.
      3. Send the **Stage 2 Implementation Handoff Card** (preserving all non-`.trellis/` metadata: branch/baseline/`PLAN_COMMIT_SHA`, `MODEL_CONFIG`, authorizations, `COORDINATOR_THREAD_ID`, UI mockup/constraints, completion evidence checklist) to the **same `<TASK_THREAD_ID>`**:
         `t3_thread_send({ threadId: "<TASK_THREAD_ID>", mode: "queue", freshContext: true, message: "<Stage 2 Card>" })`
    - **Case B — Planning-only pause (`ready` / written plan pending approval, `implementationAuthorized: false`) → user approves implementation later**:
      1. Present the completed plan to the user for approval (do NOT send Stage 2 yet while `implementationAuthorized == false`).
      2. Once the user grants implementation authorization, **first** send a Stage 1 completion follow-up (`mode: "queue"`, WITHOUT `freshContext: true` yet) to the **same `<TASK_THREAD_ID>`** instructing it to:
         - **If `HAS_TRELLIS=yes`**: (a) complete `/t3-tri-plan` Phase 6 activation (`activate-task` → `FRESH=1`, `PHASE6_STATE=activated`, `NEXT_STAGE=done`), (b) commit updated `.trellis/` activation artifacts cleanly (`PLAN_COMMIT_SHA`), (c) re-run `t3-tri-plan-state.sh check-freshness` AFTER that commit to confirm `FRESH=1`, `PHASE6_STATE=activated`, `NEXT_STAGE=done`, (d) patch `t3-workflow-state.json` (`implementationAuthorized: true`, `taskDir`, updated `planCommitSha`), and (e) verify `t3-workflow-state.sh check-stage-ready --for stage2` returns `READY=1` and report back.
         - **If `HAS_TRELLIS=no`**: (a) commit the approved written design/acceptance plan cleanly if stored in-repo (recording `planCommitSha` and `planDocRef`, or recording `planDocRef` if external), (b) patch `t3-workflow-state.json` (`implementationAuthorized: true`, `planDocRef`, `planCommitSha`), and (c) verify clean working tree and `t3-workflow-state.sh check-stage-ready --for stage2` returns `READY=1` and report back.
      3. Only AFTER that Stage 1 completion report confirms `READY=1`, proceed to Case A steps 2–3 to send the **Stage 2 Implementation Handoff Card** with `freshContext: true`.
  - **Stage 2 → Stage 3 Transition (Calibrated Implementation → CR & PR, Same Thread `freshContext: true`)**:
    1. Verify Stage 2 reported `IMPLEMENTED_SHA`, `planCalibration.status` (`passed` or `passed-with-notes` — if `blocked-replan-required`, stop and resolve with the user instead of entering CR!), clean working tree, and `check-stage-ready --for stage3` passed.
    2. Optional model swap: if the user asked for a different `HOST` model for CR, call `t3_thread_configure` first.
    3. Send the **Stage 3 CR & PR Handoff Card** to the **same `<TASK_THREAD_ID>`**:
       `t3_thread_send({ threadId: "<TASK_THREAD_ID>", mode: "queue", freshContext: true, message: "<Stage 3 Card>" })`
  - For routine ad-hoc steering or follow-up fixes, use `t3_thread_send` (`mode: "steer"` or `"queue"`; reserve `freshContext: true` for clean stage boundaries where persisted `t3-workflow-state.json` is up to date), and spawn new task cards only after coordinating with the user.
- **On-demand task wrap-up & `settle` (NEVER auto-triggered on PR completion)**:
  - Keep task worktrees, warm `DerivedData`, and simulators untouched after a PR opens so the user can manually test and fix any discovered bugs without rebuilding from scratch.
  - Only when the **user explicitly instructs** the coordinator to wrap up or `settle` a task (or the user invokes `/t3-task-cleanup` directly in the task session):
    1. Send a wrap-up instruction to the task session via `t3_thread_send({ threadId: "<TASK_THREAD_ID>", mode: "auto", message: "请立即执行 /t3-task-cleanup 清理本任务临时文件、子 worktree、已合流临时分支及本会话独占的模拟器与 DerivedData，完成后回报 git status、df -h . 与清理回执。" })`.
    2. Wait (`t3_thread_wait`) or read (`t3_thread_read`) the task session's `/t3-task-cleanup` receipt and confirm cleanup completed cleanly.
    3. If the user asked to `settle` the task thread, call `t3_thread_organize({ threadId: "<TASK_THREAD_ID>", action: "settle" })` and mark the task settled in the coordinator ledger.
- **Coordinator-serialized `.trellis` push (ONLY when explicitly authorized by user)**:
  1. Run `git fetch origin "<TARGET_BRANCH>"` and anchor `FETCHED_TARGET_SHA=$(git rev-parse "refs/remotes/origin/<TARGET_BRANCH>")`. Prepare a clean local checkout starting strictly from `FETCHED_TARGET_SHA`.
  2. For each task card's declared artifact commit SHA(s), verify each is a single-parent non-merge commit (`git rev-list --parents -n 1 "$SHA"` has 2 hashes) and audit `git diff --name-status -z --no-renames "${SHA}^" "$SHA"` so **every single touched path in every individual commit** lies strictly inside **that card's exact authorized `.trellis/` path(s)** (never allow an unauthorized `.trellis` file added in commit 1 and deleted in commit 2 to slip into remote history!). Apply cleanly; on conflict or any out-of-scope path, `--abort` and **pause**.
  3. Record `FINAL_SHA=$(git rev-parse HEAD)` and audit the **entire actual push range** before pushing:
     - `git rev-list "$FETCHED_TARGET_SHA".."$FINAL_SHA"` contains **only** the expected replayed artifact commits, and EVERY commit in that list individually passes the exact authorized `.trellis/` path check;
     - `git diff --name-status -z --no-renames "$FETCHED_TARGET_SHA" "$FINAL_SHA"` touches **only** the declared authorized `.trellis/` path(s).
  4. Push strictly by audited source SHA **and** expected remote old-OID lease (prevents silent push if remote rewound to an older ancestor!):
     ```bash
     git push --force-with-lease="refs/heads/<TARGET_BRANCH>:${FETCHED_TARGET_SHA}" origin "${FINAL_SHA}:refs/heads/<TARGET_BRANCH>"
     ```
     (Verify fast-forward ancestry `git merge-base --is-ancestor "$FETCHED_TARGET_SHA" "$FINAL_SHA"` before pushing; if the lease rejects because remote moved or rewound, **re-fetch, re-prepare, and re-audit from scratch**.)
