# T3 Branch Coordinator — Adaptive Design-Tree Requirement Interview (On-Demand Only)

Read this file during **Step 1** when a user brings a vague, medium/large, high-risk, or multi-branch requirement to `$t3-branch-coordinator` (or explicitly asks to drill into / clarify requirements). This protocol is **self-contained** — it does not depend on any external `/grill-me` or `grilling` skill being installed.

---

## 1. Adaptive Trigger & Bypass Matrix

Evaluate clarity and blast radius **after** an initial read-only codebase inspection (never before). **Precedence**: verified `$t3-handoff` payloads take the gap/conflict check first; otherwise **high risk overrides small diff size** — only **clear, low-risk** changes may skip or lighten the interview.

| Incoming Request Type | Interview Mode | What to Do |
| --- | --- | --- |
| **Vague / medium / large / high-risk / multi-branch change** — including small changes with data deletion/migration, compatibility, security, or rollback impact (or user asks to clarify/grill) | **Deep Design-Tree Interview** | Run Sections 2–4 to settle every open product, data-safety, compatibility, rollback, and acceptance decision (skip already-unambiguous facets). |
| **Clear, low-risk single-point bugfix or explicit small change** (unambiguous behavior, scope & zero migration/rollback risk) | **Skip / Lightweight** | Inspect codebase, ask **0–1** genuinely blocking question (if any), and proceed directly to Step 2 confirmation card. |
| **External `$t3-handoff` finalized spec / UI payload** | **Gap- & Conflict-Only Check** | Verify referenced artifact paths and cross-check against live code first. **Never re-ask already-settled decisions**; interview ONLY genuine gaps (e.g., missing acceptance/rollback criteria) or conflicts found in the codebase. |
| **Autonomous Mode (`ACTIVE=1`)** | **Context-Aware** | Interactive requirement intake from the user still runs normally; unattended hourly patrols and background decision gates follow `/t3-autonomous-mode` instead of stalling for human interview replies. |

---

## 2. Fact-Finding First & Design-Tree Mechanics

1. **Investigate Facts Yourself First (Zero Lazy Questions)**:
   - Before asking the user anything, inspect relevant code owners, existing product patterns/design tokens, git history, tests, and docs.
   - **Never ask the user facts verifiable from the repository or environment** (e.g., current file paths, existing data schema, framework version, whether a helper exists). Reserve questions exclusively for unsettled product, UX, scope, compatibility, or trade-off decisions.
2. **Walk the Design Tree by Frontier**:
   - Model open decisions as a **dependency tree**: each settled choice reshapes the tree and unlocks downstream branches.
   - **Dependent decisions → strictly 1 question per turn**: if Question B depends on the answer to Question A, NEVER ask B in the same turn or guess A's answer. Wait for A to settle first.
   - **Strictly independent frontier decisions → 1–2 questions per round (hard cap: 3)**: only bundle multiple questions in one round when they are completely orthogonal and high-impact.
3. **Product-First Framing + Recommended Answer (Mandatory for Every Question)**:
   - Frame every question and option from a **product & user perspective**: real user scenario, UX/behavior difference, data/compatibility risk, and delivery pace. Attach file paths, internal fields, or technical details only as brief supporting context — never substitute code jargon for business impact.
   - **Every question MUST include a concrete recommended answer** and a 1–2 sentence rationale explaining the trade-off.
4. **Cross-Harness Interaction Format**:
   - **When the host provides a structured choice tool** (`ask_question` in Antigravity/T3, `AskUserQuestion` in Claude Code, etc.): prefer it for clear single-choice or multi-choice product decisions, placing the recommended option **first** prefixed with `(Recommended)`. Avoid choice cards for trivial yes/no or inherently open-ended free-text answers.
   - **Fallback / plain-chat hosts** (e.g., Codex or when free-text input is needed): render compact numbered Markdown:
     ```markdown
     ❓ **Q1 — <简短决策主题>**
     <用产品/用户视角说明背景与核心分歧>
     - A. <选项 A（业务效果与权衡）>
     - B. <选项 B（业务效果与权衡）>

     ➡️ **推荐：A** — <1–2 句取舍理由>
     ```
   - Never reopen settled decisions or ask about routine engineering choices already dictated by repository conventions or accepted criteria.

---

## 3. Coverage Boundaries, UI Gate Handoff & Exit Rules

Use these dimensions as a **mental pruning checklist** (only ask about dimensions that are genuinely ambiguous or consequential for this task — never run it like a rigid bureaucratic questionnaire):

1. **Goal & User Scenario**: who triggers it, what concrete problem it solves, and the primary happy path.
2. **Behavior Branches & Edge States**: key empty, loading, error, conflict, permission, or concurrency behaviors that visibly affect users.
3. **Non-Goals & PR Scope Budget**: what is explicitly **out of scope** now; if the request spans 3+ orthogonal subsystems or exceeds single-PR scope (`> ~12` prod files / `> ~600–800` prod lines), propose stacked splits before locking scope.
4. **Compatibility, Data Safety & Migration**: impact on existing users, stored data, older clients/versions, external contracts, and rollback expectations.
5. **Acceptance Criteria**: concrete new, retained, and intentionally changed outcomes plus required test/runtime verification evidence.
6. **UI Gate Handoff Boundary (No Text-Only Visual Bikeshedding)**:
   - Text interviews settle **product flow, information hierarchy, interaction rules, states, and constraints**.
   - **Do NOT endlessly debate visual layout, spacing, or styling in text.** If genuine visual/layout choices remain unresolved, record them explicitly as **"UI 待出图对比项"** and hand them off cleanly to **Step 2a Dual-Model UI Mockups** (`coordinator-templates.md` Section A) — unless bypassed by verified `$t3-handoff` `UI_SIGN_OFF=completed`.

### Convergence & Fast-Exit Rules
- **Natural Convergence**: stop immediately once no blocking product/design question remains and acceptance criteria are clear. Do not exhaust low-value hypothetical branches.
- **User Fast-Exit (Always Honored)**: at any round, if the user replies with a shortcut such as `"其余按推荐来"`, `"够了，直接派卡"`, or `"go with recommendations"`, stop interviewing immediately, adopt your stated recommendations for the remaining open items, and surface them transparently under **剩余假设（Assumptions）** in the alignment summary.

---

## 4. Requirement Alignment Summary & Downstream Propagation

Before presenting the Step 2 confirmation card (or directly above it for compact tasks), output a concise **需求对齐摘要** for user sanity-check:

```markdown
### 需求对齐摘要
- **目标与场景**：<核心用户问题与目标结果>
- **已拍板决策（Locked）**：
  1. <决策 1>
  2. <决策 2>
- **Non-Goals（明确不做）**：<逐项列出排除边界>
- **剩余假设（Assumptions）**：<未展开项采用的默认方案；无则写“无”>
- **验收口径与证据**：<新增/保持不变/有意变更的结果 + 必需测试/运行证据>
- **UI 交棒**：<无 UI 变更 / 沿用已核验 handoff 定稿 / 交 Step 2a 双模型出图对比（列明待比较点）>
```

### Zero-Schema-Break Downstream Handoff (Surviving `freshContext: true`)
Propagate the confirmed summary into existing dispatch contracts without modifying `group-command.schema.json`, and persist it into the committed locked Plan so boundaries survive `freshContext: true` and HOST model changes across stages:
1. **`task.launch` Launch Brief (`BRIEF.goal`) & Legacy/Small-Direct Card (`B1 ## 任务目标`)**: embed the concise **目标与场景 / 已拍板决策 / Non-Goals / 剩余假设** verbatim, plus this explicit downstream lock line:
   > `已拍板决策已与用户对齐锁定：Stage 1（/t3-tri-plan 或书面规划）不得重复向用户盘问上述已拍板产品决策（仅在发现代码/架构事实冲突或新出现的阻塞权衡时才通过 decision.required 回抛），且必须将本摘要中的「已拍板决策、Non-Goals 与剩余假设」原样持久化写入已提交的锁定计划（prd.md / design.md 或 planDocRef）；Stage 3（/t3-cr-loop）从锁定计划读取上述已拍板决策与 Non-Goals 传入 --scope-brief，确保跨 freshContext: true 审查边界不丢失。`
2. **Stage 3 Durable Read-Back**: because `t3-workflow-state.json` and `t3-flow.py context` do not project `BRIEF.goal`, Stage 3 (`references/stage3.md` and `coordinator-templates.md` Section B3) ALWAYS reads locked decisions and Non-Goals from the committed locked Plan (`prd.md` / `design.md` or `planDocRef`) and passes them via `--scope-brief` when initializing/preparing `/t3-cr-loop`.
3. **Acceptance Evidence (`meta.completionEvidence`)**: translate the agreed **验收口径与证据** into concrete, verifiable checklist items (covering new, retained, and intentionally changed behavior).
4. **UI Gate Output**: if Step 2a runs after the interview (or `$t3-handoff` supplies verified artifacts), forward the approved mockup paths and constraints via `uiMockupRef` / `uiConstraints` alongside the locked summary.
