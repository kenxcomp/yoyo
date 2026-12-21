# T3 Branch Coordinator — Templates, UI Gate & Cold-Path Procedures (On-Demand Only)

Read the relevant section of this file **ONLY** when:
- **Section A**: unresolved visual or interaction choice (Step 2a dual-model UI mockups).
- **Section B**: legacy or Small Direct cards (or standalone `/clear` fallback).
- **Section C**: handling Case B (planning-only → later approval), on-demand wrap-up / `settle`, or authorized serialized `.trellis` pushes.

---

## Section A — Step 2a Dual-Model UI Design Gate (Unresolved Choices Only)

Skip comparison for a specified fix or established pattern. Keep visual constraints and check real behavior. Never create a comparison event without an actual comparison.

> **External Pre-Approved Handoff Bypass (`UI_SIGN_OFF=completed`)**: when the incoming message is a `/t3-handoff` payload (or explicit user handoff) with **`UI_SIGN_OFF=completed`** and absolute path(s) to externally finalized UI design files (HTML/Markdown/images), **first read and verify those files exist and are readable** — if valid, summarize the key visual/interaction constraints, **skip Steps 1–4 below (do NOT launch dual-model designers or record a UI comparison)**, proceed directly to Step 2 risk routing & Step 3 task-card launch, and pass the verified absolute paths and constraints in taskMeta.uiMockupRef/uiConstraints (legacy B1 and B2 UI fields). If any referenced file is missing/unreadable or `UI_SIGN_OFF != completed`, fall through to Steps 1–5 normally.

1. Resolve one new `UI_A,UI_B` batch via the coordinator command. Use its two targets in order. Assign a unique `clientRequestId` per slot and launch 2 parallel read-only delegates via `delegate_task` (`role: "design"`, `isolation: "shared"`, `mode: "async"`; **omit `runtimeMode`** — NEVER pass `approval-required`; under ACP fallback ALWAYS invoke `bash "$WORKFLOW_DISPATCH" --provider ... --model ... --options-json ... --role design --isolation shared --mode async --client-request-id ... --task-file ...`):
   - Use `targets[0]` for Designer A and `targets[1]` for Designer B, including their resolved options.
   - Record each slot's `clientRequestId`, `taskId`, and verbatim `link`.
   - **Async recovery**: follow `next` (never poll); retry unconfirmed transport error with exact original `clientRequestId`; never re-launch a slot with a `taskId`; handle `hasPendingQuestion` via `t3_pending_request`, surface `pendingApproval` to user, cancel unneeded slots via `task_cancel`.
2. Brief both with existing UI files/design system, requirements, and platform constraints; ask for a self-contained HTML visual mockup (≤2000px or cleanly split sections) + trade-off notes without editing source files.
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

---

## Section B — Standalone and legacy task cards

For new local three-stage protocol tasks follow [communication.md](communication.md) instead of B1–B3. Keep the templates below for small-direct tasks, in-flight unbound tasks and workers without shared local state. Never combine legacy callbacks with protocol results.

Dynamically fill `<TARGET_BRANCH>`, `<BASE_REF>`, `<EXPECTED_BASE_SHA>`, `<MODEL_CONFIG>`, `<COORDINATOR_THREAD_ID>`.

### B1. Stage 1 / Small Direct Launch Card (`t3_thread_launch` `message`)

```markdown
## 任务目标
<目标、背景、已拍板需求决策、明确 Non-Goals 与剩余假设（已拍板项默认锁定：Stage 1 仅在发现代码事实冲突时才回抛 decision.required，且必须将已拍板决策、Non-Goals 与剩余假设原样写入已提交的锁定计划 prd.md/design.md 或 planDocRef，供 Stage 3 跨 freshContext 读取并传入 --scope-brief）；若含 UI 改动附拍板约束与 HTML 设计稿路径/正文>

## 授权与模型配置（优先于 skill 默认值）
- 实施授权：<已授权直接实施 / 仅规划至审批暂停>
- 发布授权：<已授权验证后提 PR（base=<TARGET_BRANCH>） / 仅本地收敛不推送>
- 模型配置：`<HOST 批次返回的 modelConfig，含 _routing>`。原样写入 `taskMeta.modelConfig`。各阶段用 `export T3_MODEL_WORKFLOW="$(git rev-parse --git-dir)/t3-workflow-state.json"` 恢复范围和用户指定项，每批新派发前重读面板，同批和重试复用同一份回执。

## 执行流程
- <中大型/中高风险（三段式同线程 `freshContext: true`，本轮仅执行 Stage 1 规划段）：>
  1. 解析 `t3-workflow-state.sh` 初始化 worktree 私有状态（`stage: "stage1-planning"` 与完整 `taskMeta`）。
  2. `HAS_TRELLIS=yes`：跑 `/t3-tri-plan` 至 Phase 6 `activated`（`FRESH=1`、`PHASE6_STATE=activated`、`NEXT_STAGE=done`；仅规划授权则停在 `ready`）；`HAS_TRELLIS=no`：输出书面设计与验收方案获批。
  3. 独立提交规划产物得 `PLAN_COMMIT_SHA`，确认树干净；Trellis 激活后在提交后再跑一次 `check-freshness` 确认仍为 `FRESH=1 / activated / done`；`t3-workflow-state.sh patch` 写入 `taskDir`/`planDocRef` 与 `planCommitSha`，验证 `check-stage-ready --for stage2`（已授权实施时须 `READY=1`）。
  4. `t3_thread_send(mode: "queue")` 回报统筹后**立即结束本轮进入 idle**，等待 Stage 2 `freshContext: true` 交接卡。
- <小型低风险（单段直做，不走 `/t3-tri-plan`、`/t3-tdd-adversarial`、`/t3-cr-loop`）：>
  1. 直接实现并完成全部必要测试/构建/lint，绑定「完成的证据」至 `VERIFIED_SHA == HEAD`（工作区干净）。
  2. 已授权发布时确认 `origin/<TARGET_BRANCH>` 存在（否则记 `publish-held` 报统筹），刷新并在目标前移时 rebase + 重验更新 `VERIFIED_SHA`，按下方「PR 推送与核对步骤」交付。
  3. **禁止自动执行 `/t3-task-cleanup`**：保留工作区、热 `DerivedData`、模拟器与待清理清单供手动测试。

### PR 推送与核对步骤（已授权发布共用）
- 精确 SHA 推送：`git push -u origin "${VERIFIED_SHA}:refs/heads/<task-branch>"`。
- 查已有 PR（`pull_request_list` / `pull_request_read`）：首次建 PR 在独占检出且本地/upstream/远端 ref 均等于 `VERIFIED_SHA` 时用 `pull_request_create`（否则 `gh pr create --base <TARGET_BRANCH> --head <task-branch>`）；已有 PR 更新前先验 `repo`/`base`/`head`（`base != <TARGET_BRANCH>` 用 `gh pr edit --base` 修正或报统筹），开/改后回读确认 `base` 与 `head == VERIFIED_SHA`。

## 工作区、分支与交付约定
- 预期工作区：`<worktree | root: PATH | existing_worktree: PATH>`；分支 `<task-branch>`，基线 `<BASE_REF>` @ `<EXPECTED_BASE_SHA>`；预存脏状态：`<clean | 清单及隔离规则>`。
- **启动自检（写入前强制）**：核验路径、分支、基线与脏状态；严禁直接在 `<TARGET_BRANCH>` 提交业务代码或自行 push `<TARGET_BRANCH>`。
- **构建缓存复用与测试入口**：若任务使用隔离构建/测试输出根目录（如 `--output-dir` / `-derivedDataPath` 等），首次创建即固定单一路径并通过 `t3-workflow-state.sh upsert-build-output` 登记，跨 Stage 与各测试/CR 轮次一律复用 `ownership.buildOutputs[]` 路径（**禁止按轮次或单次命令新建临时冷构建目录**），保留至 `/t3-task-cleanup` 统一回收；若仓库提供统一 test runner / 并发锁脚本，测试验证必须优先通过该 runner 执行，禁止绕过 runner 裸跑。

## 完成的证据（必填，绑定最终 HEAD SHA）
- [ ] <测试命令、预期用例 ID 与结果> / <TDD 逐 ID 红绿证明> / <真实运行证据> / <构建/lint/PR base+head SHA> / <待清理资源清单>

## 协调与汇报规则
1. 严禁私自调用 `t3_thread_launch` 或 `create_threads`；例行汇报用 `t3_thread_send(mode: "queue")`，紧急阻塞用 `mode: "auto"`。
2. 缺失 T3 MCP 工具且存在 `T3_ACP_MCP_NODE` 时：`delegate_task` 统一走 `scripts/t3-delegate-dispatch.sh`（严禁传 `runtimeMode: "approval-required"`，省略以继承父线程模式），其余工具走 `acp-mcp-call <tool_name> '<json>'`。
3. **阻塞/熔断/风险/需用户拍板汇报格式（必填两段式）**：
   - **① 业务影响摘要**：用产品/用户听得懂的话说清真实触发条件、最坏可见后果及各备选方案的业务取舍对比（体验/数据安全/兼容/节奏），**不要堆砌函数名、内部表名或类目号**；
   - **② 技术证据与定位**：附上 SHA、文件/行号、类目号（`Cn`）与验证证据，供统筹核验与后续派活。
```

### B2. Stage 2 实施交接卡（同 `<TASK_THREAD_ID>`，`freshContext: true`）
> 每次交接前按统筹 Step 4 重新读取 HOST，在任务线程空闲时核对并应用，再发送新阶段卡。

```markdown
## Stage 2 — 实施与 Plan 校准（全新上下文，同线程同 worktree）
- **分支与基线**：`TASK_BRANCH=<task-branch>` | `TARGET_BRANCH=<TARGET_BRANCH>` | `BASE_REF=<BASE_REF>` | `EXPECTED_BASE_SHA=<EXPECTED_BASE_SHA>` | `PLAN_COMMIT_SHA=<PLAN_COMMIT_SHA>`
- **状态恢复**：先跑 `t3-workflow-state.sh show --summary` 与 `check-stage-ready --for stage2`；从 `taskMeta.modelConfig._routing` 恢复范围与用户指定项，按 TDD 协议逐批解析。
- **授权与统筹**：实施=`已授权` | 发布=`<PR into TARGET_BRANCH / 本地收敛>` | `COORDINATOR_THREAD_ID=<COORDINATOR_THREAD_ID>` | UI=`<路径/约束或无>`
- **「完成的证据」Checklist**：<逐条列出>

## 本阶段步骤（严禁本轮直接跑 `/t3-cr-loop`）
1. 读取锁定 Plan（`.trellis/tasks/<task>/{prd,design,implement}.md` + `*.jsonl` 或 `planDocRef`）与 `t3-workflow-state.json`，patch `stage: "stage2-implementing"`；若存在已登记的 `ownership.buildOutputs[]` 构建输出根目录则直接复用（首次创建时固定单一路径并通过 `upsert-build-output` 登记，禁止另起冷构建目录），测试验证优先通过仓库级 test runner 执行（禁止绕过 runner 裸跑）。
2. 符合 TDD 则跑 `/t3-tdd-adversarial` Step 1–5.2（全程通过 `t3-workflow-state.sh` 持久化归属与状态）；TDD 豁免则记 `workflowTier: "single-track"` + `tddExemptReason` + `upsert-simulator`/`upsert-build-output`，单轨实现并全量验收。
3. 执行 **Step 5.2.5 Implementation-vs-Plan 校准门禁**：逐项核对 Plan，发现实质性偏差则记 `blocked-replan-required` 暂停报统筹（按 B1 两段式汇报：**① 业务影响摘要 + ② 技术证据与定位**）；通过后干净提交、调用 `record-calibration` 并确认 `check-stage-ready --for stage3` 为 `READY=1`。
4. `t3_thread_send(mode: "queue")` 回报 `IMPLEMENTED_SHA`、校准摘要与 `STATE_FILE`，**立即结束本轮进入 idle**，等待 Stage 3 `freshContext: true` 交接卡。
```

### B3. Stage 3 CR & PR 交接卡（同 `<TASK_THREAD_ID>`，`freshContext: true`）

```markdown
## Stage 3 — 代码审查（`/t3-cr-loop`）与 PR 交付（全新上下文，同线程同 worktree）
- **分支与基线**：`TASK_BRANCH=<task-branch>` | `TARGET_BRANCH=<TARGET_BRANCH>` | `BASE_REF=<BASE_REF>` | `EXPECTED_BASE_SHA=<EXPECTED_BASE_SHA>` | `IMPLEMENTED_SHA=<IMPLEMENTED_SHA>`
- **只读恢复入口**：仅读锁定 Plan + `t3-workflow-state.sh show`（同步恢复已登记的 `ownership.buildOutputs[]` 固定构建目录），核验 `HEAD == IMPLEMENTED_SHA` 且 `check-stage-ready --for stage3` 通过后 patch `stage: "stage3-cr-pr"`。
- **MODEL_CONFIG / 授权**：每轮重新解析，审查前执行 `export T3_MODEL_WORKFLOW="$(git rev-parse --git-dir)/t3-workflow-state.json"` | 发布=`<PR/本地>` | `COORDINATOR_THREAD_ID=<COORDINATOR_THREAD_ID>`

## 本阶段步骤
1. 以 `EXPLICIT_BASE=<BASE_REF>` 与指定 `CR_LOOP_TIER=<high-risk|standard|ui-light>` 执行 `/t3-cr-loop`（严禁 `create_threads`/`t3_thread_launch` 替代 `delegate_task`；缺失工具走 ACP）：
   - **PR 风险分级预设**：
     - **高风险数据 / 同步 / 并发事务 PR**（默认 `CR_LOOP_TIER=high-risk`）：按配置组建 Council + 完整收敛（`ROUND_CAP=3`、`MAX_ROUNDS=8`、`RISK_PROMPT_ROUND=2`、`MAX_CYCLES=2`，第 2 轮起若 `P0=0 && P1=0 && P2>0` 强制进 Step `4r` 显式签收并保留 `confirmation-full`）。
     - **常规产品功能 PR**（`CR_LOOP_TIER=standard` 或 `t3-cr-state.sh init --tier standard`）：均衡档（`ROUND_CAP=2`、`MAX_ROUNDS=6`、`RISK_PROMPT_ROUND=2`，保留 Council 与安全底线，非崩溃 P2 从第 2 轮起提前收口至 Step `4r`）。
     - **纯 UI / 动画 / 文案 / 局部交互调整 PR**（`CR_LOOP_TIER=ui-light` 或 `t3-cr-state.sh init --tier ui-light`）：轻量档（`ROUND_CAP=2`、`MAX_ROUNDS=4`、`RISK_PROMPT_ROUND=2`，非崩溃 P2 从第 2 轮起提前收口至 Step `4r`）。
   - **边界注入与争议裁决**：启动 `init`/`prepare` 时从已提交的锁定计划（`prd.md` / `design.md` 或 `planDocRef`）读取已拍板需求决策、Non-Goals 与信任边界并通过 `--scope-brief` 注入；若任意轮次出现明显超纲或过度工程化的阻断项，严禁硬写重型补丁或静默忽略，走 Step `4d` 提请用户通过 `adjudicate-scope --user-confirmed` 显式裁决。
   - **修复分流**：小修由 `HOST` 直接做；P0/P1 核心逻辑或 `step-back` 保留 5a 后按 TDD 协议重新解析并串行委派 `BLUE`（`isolation: "shared"`，登记 `upsert-delegate` 并审计终态/HEAD/树干净/范围）。
   - **分层测试与缓存复用（遵循 `t3-cr-loop` `review-protocol.md` 单一权威定义）**：中间修复轮（`5b`/`4s`）只跑最小 focused/模块边界测试；完整验证留到收敛后 Step 8 统一执行一次。所有构建/测试验证必须复用 `ownership.buildOutputs[]` 中已登记的固定路径（首次创建即 `upsert-build-output`，**严禁按 CR 轮次新建临时冷构建目录**），并优先走仓库级 test runner（禁止绕过 runner 裸跑）。
   - **任何 rebase 后**：通过 `t3-workflow-state.sh patch` 写回重映射的 `planCommitSha`、TDD `contractSha` 与 `postRedHead`/`postBlueHead`（`remapped` 或 `invalidated`），校验 `compute-red-tree`（变动则补 Step 5.2 replay），跑聚焦验证刷新 `record-calibration` 后回 `stage3-cr-pr`。
2. **共同交付门禁与 PR 发布（同一候选 SHA 不重复跑完整验证）**：
   - 若已授权发布：确认 `origin/<TARGET_BRANCH>` 存在（否则 `publish-held`），核验 `PR_TARGET_TIP` 为 `LAST_REVIEWED_HEAD` 祖先且 `REVIEWED_BASE_SHA == PR_MB`（不满足则 rebase、写回重映射 SHA、以 `PR_TARGET_TIP` 重跑 `/t3-cr-loop`）。
   - TDD 路径校验 `compute-red-tree`（变动则补 Step 5.2 replay）；直接复用 `/t3-cr-loop` Step 8 已在该干净 `VERIFIED_SHA == LAST_REVIEWED_HEAD` 上通过的完整验证证据（未覆盖全量项时补齐；若因此改代码须提交并回 `/t3-cr-loop` Step 3 重收敛）。
   - 只要 `HEAD` 变化 **或** `planCalibration.verifiedTests` 尚未记录 `VERIFIED_SHA` 上的最终完整验证证据，刷新 `record-calibration` 并确认 `check-stage-ready --for stage3` 为 `READY=1`。
   - 推送或写入 `completed` 前最后一次实时复验：工作区干净、`HEAD == LAST_REVIEWED_HEAD == VERIFIED_SHA`，且发布时重新抓取 `origin/<TARGET_BRANCH>` 确认精确覆盖不变，再按 B1「PR 推送与核对步骤」交付（或本地完成）并 patch `crState` 与 `stage: "completed"`。
3. **禁止自动 `/t3-task-cleanup`**；保留热 `DerivedData`、模拟器与 `t3-workflow-state.json`，用 `t3_thread_send(mode: "queue")` 回报最终 SHA、PR 与完整证据（如遇 `4c`/`4r`/阻塞需用户拍板，须按 B1 两段式回报：**① 业务影响摘要 + ② 技术证据与定位**）。
```

### B4. Optional standalone recovery after context loss (No Coordinator)
- Stage 1 落盘 `PLAN_COMMIT_SHA` 与 `t3-workflow-state.json` 后提示用户执行 `/clear`，再发“继续 Stage 2（读取 `t3-workflow-state.json` 与 Plan 进入实施）”。
- Stage 2 `record-calibration` + `READY=1` 后同样提示 `/clear`，再发“继续 Stage 3（读取 `t3-workflow-state.json` 与 Plan 执行 `/t3-cr-loop` 与 PR 交付）”。

---

## Section C — Step 4 Cold Paths: Case B Approval, Wrap-Up/`settle` & Serialized `.trellis` Push

### C1. Case B — Planning-Only Pause (`implementationAuthorized: false`) → Later Approval
1. Present completed plan for approval (do NOT send Stage 2 yet).
2. Once approved, send a Stage 1 completion follow-up (`mode: "queue"`, WITHOUT `freshContext: true` yet) to the **same `<TASK_THREAD_ID>`**:
   - `HAS_TRELLIS=yes`: run `/t3-tri-plan` Phase 6 `activate-task` → commit `.trellis/` (`PLAN_COMMIT_SHA`) → re-run `check-freshness` AFTER commit (`FRESH=1 / activated / done`) → patch `t3-workflow-state.json` (`implementationAuthorized: true`, `taskDir`, `planCommitSha`) → verify `check-stage-ready --for stage2` (`READY=1`).
   - `HAS_TRELLIS=no`: commit approved plan if in-repo → patch `implementationAuthorized: true`, `planDocRef`, `planCommitSha` → verify clean tree & `check-stage-ready --for stage2` (`READY=1`).
3. Only after `READY=1` returns, proceed to Case A to send Stage 2 with `freshContext: true`.

### C2. On-Demand Wrap-Up & `settle` (NEVER Auto-Triggered on PR Open)
Only when explicitly instructed by the user:
1. Send to `<TASK_THREAD_ID>` (`mode: "auto"`): `"请立即执行 /t3-task-cleanup 清理本任务临时文件、子 worktree、已合流临时分支及本会话独占的模拟器与 DerivedData，完成后回报 git status、df -h . 与清理回执。"`
2. Wait for the cleanup receipt (`git status` clean, zero active delegates, worktrees/temp branches/simulators/`DerivedData` handled).
3. Run `t3_thread_organize({ threadId: "<TASK_THREAD_ID>", action: "settle" })`.

### C3. Optional Coordinator-Serialized `.trellis` Push (Explicit User Authorization Only)
1. Never let task cards push `<TARGET_BRANCH>` directly; process reported artifact SHAs **one at a time**.
2. Refresh `origin/<TARGET_BRANCH>`, verify `REMOTE_TARGET_SHA` is ancestor of `<artifact-sha>`, audit **every commit** in the actual push range via `git log --name-status --no-renames "$REMOTE_TARGET_SHA..<artifact-sha>"` (ensuring zero unauthorized paths even if later deleted), push strictly with lease `git push --force-with-lease="refs/heads/<TARGET_BRANCH>:$REMOTE_TARGET_SHA" origin "<artifact-sha>:refs/heads/<TARGET_BRANCH>"`, and update `<EXPECTED_BASE_SHA>`.
