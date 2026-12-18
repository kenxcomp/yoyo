<div align="center">

# T3 Tri-Plan

**面向 T3 Code 的三方盲审 Trellis 规划与设计审查收敛流水线**

*三个模型各自盲设计，匿名评委先做决定，之后才揭示谁写了哪份方案。*

[![Version](https://img.shields.io/badge/version-1.1.0-c9ff5c?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)
[![Skills](https://img.shields.io/badge/skills-1-8f82ff?style=flat-square&labelColor=16171d)](skills/t3-tri-plan/SKILL.md)
[![T3 Code](https://img.shields.io/badge/T3_Code-native-f3f3ef?style=flat-square&labelColor=16171d)](#宿主工具要求)
[![Trellis](https://img.shields.io/badge/Trellis-compatible-ffd27a?style=flat-square&labelColor=16171d)](#与原生-trellis-入口的兼容边界)
[![License](https://img.shields.io/badge/license-MIT-a5a7b2?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)

[English](README.md) · **简体中文**

[为什么用 Tri-Plan](#为什么用-tri-plan) · [快速开始](#快速开始) · [七阶段流水线](#七阶段流水线) · [配置](#配置与单次覆盖) · [安全](#安全完整性与-trellis-兼容) · [测试](#验证与测试)

</div>

![T3 Tri-Plan 路由图：Step 0 宿主预检与阶段 0 PRD，三位盲设计者，揭示前锁定的匿名评委，常规或严格设计审查及阶段 4 修订，再到阶段 5 计划校验与阶段 6 进程锁定激活。](docs/images/t3-tri-plan-routing.svg)

T3 Tri-Plan 是一个只包含 `/t3-tri-plan` 一个技能的独立插件。它可用于任何带 `.trellis/` 的仓库，且不会修改仓库本地的 `/trellis:dual-plan`、`workflow.md` 或 `continue.md`。

## 为什么用 Tri-Plan

### 指导原则

> 一个好的设计流程，应该能够判断哪些风险必须在编码前消除，哪些风险只有进入实现、运行测试以后才能真正消除。

例如，谁有权提交结果应在设计阶段决定；两个写入者竞争、或提交过程中进程崩溃会发生什么，则应通过测试验证。

### 核心能力

| | 能力 | 保证什么 |
| --- | --- | --- |
| 🎭 | **真正的三方盲设计**（阶段 1） | 三位相互独立的只读设计者，零父线程历史、子任务零磁盘写入；回复被打乱为匿名槽位文件。 |
| ⚖️ | **匿名盲评与揭示前冻结**（阶段 2） | 全新零历史评委选出 1 个主胜出方案及精准择优项，每项都有 `CONFIRMED` 的 `file:line` 核验；决定与初始设计在揭示归属**之前**锁定。 |
| 🔁 | **按风险分级的设计审查**（阶段 3–4） | 常规任务可跳过审查轮次；严格审查在结构性轮次用多模型会审、后续轮次用单一审查者，并有轮次预算、基线漂移检查与停滞检测。 |
| 🔒 | **原子事务与安全激活**（阶段 5–6） | `flock` 事务、可重放的 `.pending.tx.json`、非种子清单校验，以及包裹 Trellis 激活全过程的 `.activation.lock`。 |

<details>
<summary><b>能力细节</b></summary>

1. **真正的三方盲设计（阶段 1）**
   - 并行派发 3 个相互独立的只读 `delegate_task` 设计者（在 `orchestrator_capabilities` 显示可用时，预推荐 `antigravity/gemini-4-neon`、`claudeAgent/claude-opus-5-5` 与 `codex/gpt-6.2-sol`）。
   - 子任务零父线程历史、零磁盘写入：方案以纯 Markdown 写在最终回复中，并由识别代码围栏的 `validate-candidate.pl` 校验。全部收齐后才原子写入打乱后的匿名槽位文件（`candidates/candidate-{a,b,c}.md`）。
2. **零历史匿名盲评与揭示前冻结（阶段 2）**
   - 全新的零历史只读盲评委对照真实仓库代码评估匿名候选，选出 **1 个主胜出方案** + **精准择优项**。每个择优项都必须有属于对应来源槽位的 `CONFIRMED` `file:line` 事实核验。评委产出的 `blind-eval.json`、`synthesis-body-locked.md` 与 `initial-design.md` 在 `reveal-blind-map` 解锁**之前**锁定。
   - 阶段 2b 机械校验 `design.md` 与揭示前的 `initial-design.md` 逐字节一致，并只向 `synthesis.md` 追加 `## Attribution Reveal` 归属表。
3. **按风险分级的设计审查（阶段 3–4）**
   - 默认以及所有既有计划都保持严格审查。对新的常规任务，协调者可以请求 `commit-phase0 --routine`。三位不同的设计者、已记录的评委、规范化组装与未变化的基线，使 `next-review` 报告 `routine-locked` 并进入阶段 5；此路径不记录任何审查轮次。若出现重大风险，激活前使用 `commit-phase0 --strict`。
   - 严格审查在 `initial-full` 与 `step-back` 轮次使用并行多模型会审，在 `incremental` 与 `confirmation-full` 轮次使用默认单一审查者。
   - 新的审查历史在提交五轮后暂停；若 step-back 之后的第一轮重复问题且无进展，会更早暂停。既有历史保留原有上限。暂停从不代表设计通过。可按 [阶段 4](references/plan-protocol.md) 精简、拆分、重新设计，或把已定契约的可执行检查移入实现计划。给出理由的延期可再追加一轮。
   - 修复 `dual-plan` 的 `step-back` 计数缺陷（提交 `step-back` 时 `step_backs_done += 1` 且 `dirty_since_step_back = 0`），在下一轮审查前强制 `disposition-required`，跨轮检查 `review_baseline_sha256`（发现干净轮次之间的源码、`REVIEW.md` 或规范漂移），并强制严格唯一键 JSON 校验（`StrictJson.pm`）与冻结基线规则锚点核验。
4. **原子 `flock` 事务与安全的阶段 6 激活**
   - 进程退出安全的 `flock` + 两阶段可重放 `.pending.tx.json`，以 Pre/Done/Conflict 三态校验发现被重建的归档源和符号链接。
   - 阶段 5 独立校验非种子 JSONL 与固化覆盖，补上 `task.py validate` 对缺失/仅种子清单的漏检。
   - 进程生命周期内持有的 `.activation.lock`、双来源 fail-closed 的 `after_start` 钩子探测、退出码为 0 时的钩子警告检测，以及在正常完成、崩溃恢复与人工处置之间共享的 `verify_activation_postconditions`。

</details>

## 快速开始

### 宿主工具要求

`t3-tri-plan` 依赖 T3 Code 的编排 MCP 工具：`orchestrator_capabilities`、`delegate_task`、`task_cancel`、`t3_thread_list` 与 `t3_thread_read`（可用时另加交互提问 `ask_question`）。目标仓库需包含 `.trellis/`。

### 安装

`t3-tri-plan` 支持两种相互独立的发现方式：

- **Marketplace 插件发现**：在 [`.agents/plugins/marketplace.json`](../../.agents/plugins/marketplace.json) 中注册。
- **全局或项目技能符号链接**：由 `scripts/install-skills.sh` 安装。它严格检查符号链接归属，从不覆盖或删除用户自有的文件或链接。

```bash
# 安装到 ~/.agents/skills/（默认）与 ~/.claude/skills/
bash plugins/t3-tri-plan/scripts/install-skills.sh
bash plugins/t3-tri-plan/scripts/install-skills.sh --target "$HOME/.claude/skills"

# 校验安装
bash plugins/t3-tri-plan/scripts/install-skills.sh --check
bash plugins/t3-tri-plan/scripts/install-skills.sh --target "$HOME/.claude/skills" --check

# 可选：只安装到某个项目，或干净卸载
bash plugins/t3-tri-plan/scripts/install-skills.sh --project /path/to/repo
bash plugins/t3-tri-plan/scripts/install-skills.sh --uninstall
```

安装后重启 T3 Code 的 agent 会话以加载 `t3-tri-plan` 技能，然后试试：

> Run t3-tri-plan on the current Trellis task.

## 七阶段流水线

| 阶段 | 名称 | 做什么 | 关键产物 |
| --- | --- | --- | --- |
| Step 0 | 宿主预检 | Trellis 预检、通过 `orchestrator_capabilities` 发现可用模型、首次配置与提供方授权 | `~/.config/t3-tri-plan/config.json` |
| 0 | 任务与 PRD | 创建或复用 Trellis 任务、撰写 PRD、选择审查模式（默认 `--strict`；仅当协调者选用时为 `--routine`） | `prd.md` |
| 1 | 三方盲设计 | 三位只读设计者基于固定 PRD 并行设计；回复经校验后打乱为匿名槽位 | `candidates/candidate-{a,b,c}.md` |
| 2a | 盲评 | 零历史评委核验事实、选出胜出方案与择优项，并在揭示前锁定决定 | `blind-eval.json`、`synthesis-body-locked.md`、`initial-design.md` |
| 2b | 揭示与组装 | `reveal-blind-map` 后机械组装；揭示后篡改会被拒绝（`POST_REVEAL_TAMPER`） | `design.md`、`research/plans/synthesis.md` |
| 3 | 设计审查 | `next-review` 路由到 `routine-locked`、会审轮或单审查者轮 | `review.md`、`review-ledger.md` |
| 4 | 受控修订 | 处置发现、固化反复出现的问题类、step-back 评估与暂停决策 | `design_revisions[]` |
| 5 | 执行计划 | 将验收映射到测试，带上每一项实现检查，校验清单 | `implement.md`、`implement.jsonl`、`check.jsonl` |
| 6 | 就绪与激活 | 完整新鲜度闸门，然后在进程锁内执行 `task.py start` | `planning-state.json`（`activated`） |

### 常规审查与严格审查

| | `--routine` | `--strict`（默认） |
| --- | --- | --- |
| 何时使用 | 协调者在创建时为边界清晰的普通任务显式选用 | 风险不明、用户或仓库要求，或重大风险涉及数据完整性、迁移、跨设备持久化、并发、授权或权益 |
| 审查方式 | `next-review` 报告 `routine-locked`，不派发审查者、不记录轮次 | `initial-full` 与 `step-back` 用会审；`incremental` 与 `confirmation-full` 用默认单一审查者 |
| 前提 | 三位有效且不同的设计者、无未决分歧的已验证评委、规范化 `commit-phase2b --assemble`、无审查活动，且 PRD、设计、候选与基线均未变化 | 收敛或已记录的用户决定 |
| 升级 | 出现重大风险时，激活前执行 `commit-phase0 --strict`（单向） | 既有严格任务之后不能改为常规 |

手动导入的评委结果、降级运行与漂移都会回到正常审查。

### 设计决策与实现检查

新审查中，每个发现都要给出严重度和 `resolution_stage`：

| `resolution_stage` | 作用 |
| --- | --- |
| `design` | 契约解决前阻断设计收敛 |
| `implementation` | 保留严重度，并为已商定的契约生成必做的测试场景 |
| `advisory` | 可选 |

重新打开的原因区分为：未解决问题、回归、修订引入的失败，以及新证据。

协调者把审查台账生成的实现检查复制到 `implement.md`。阶段 5 校验确切的问题类 ID、严重度、不变量、入口、场景与预期结果。通过此闸门只说明计划带上了这些检查；运行测试并收集证据仍是实现阶段的责任。

没有 `review_contract: 2` 的既有审查历史和未关闭批次保留原有闸门。请通过 `/t3-tri-plan` 恢复，并保持历史状态不变。

完整协议见 [references/plan-protocol.md](references/plan-protocol.md)。

## 配置与单次覆盖

安装 [T3 Workflow](../t3-workflow/README.md#local-model-settings) 后，打开 `/t3-model-settings` 并选择 **Plan & review**，即可分配三位设计者、盲评委、单一审查者和审查会审组。首次配置与提供方授权在 Tri-Plan 中完成。显式调用参数优先于面板选择。

- **用户配置**（与 `t3-cr-loop` 相互独立）：`~/.config/t3-tri-plan/config.json`（可用 `T3_TRI_PLAN_CONFIG` 覆盖路径）。首次运行时交互引导（用 `reconfigure` 重新配置）。
- **可选仓库覆盖**：`<repo-root>/.t3-tri-plan.json`。它不能设置 `authorizedProviders`；新提供方需要用户显式授权。
- **单次调用覆盖**：

| 参数 | 示例 | 作用范围 |
| --- | --- | --- |
| `designers=` | `designers=antigravity/gemini-4-neon,claudeAgent/claude-opus-5-5,codex/gpt-6.2-sol` | 阶段 1 设计者 |
| `judge=` | `judge=codex/gpt-6.2-sol:high` | 仅阶段 2a 评委；不会被 `single=` 或 `model=` 间接改变 |
| `model=` / `effort=` | `model=codex/gpt-6.2-sol` / `effort=high` | 默认模型与推理强度 |
| `council=` | `council=antigravity/gemini-4-neon:high,claudeAgent/claude-opus-5-5:high,codex/gpt-6.2-sol:high` | 阶段 3 会审轮 |
| `single=` | `single=codex/gpt-6.2-sol:high` | 仅阶段 3；与 `model=` / `council=` 冲突 |

## 安全、完整性与 Trellis 兼容

<details>
<summary><b>原子事务与进程锁定激活</b></summary>

- 每次状态变更都在进程退出安全的 `flock` 下执行，并使用两阶段可重放的 `.pending.tx.json`。恢复时以 Pre/Done/Conflict 三态校验发现被重建的归档源和符号链接。
- 阶段 5 独立校验非种子的 `implement.jsonl` / `check.jsonl` 与固化覆盖，补上 `task.py validate` 对缺失/仅种子清单的漏检。
- 阶段 6 在进程生命周期内持有 `.activation.lock`，从两个来源 fail-closed 地探测 `after_start` 钩子，即使退出码为 0 也检测钩子警告，并在正常完成、崩溃恢复与人工处置中运行共享的 `verify_activation_postconditions` 判定。

</details>

<details>
<summary><b>匿名角色输入与 v2/v3 回执</b></summary>

新批次由父线程使用 [blind-role.pl](scripts/blind-role.pl) 按已领取的槽位生成任务。新的评委运行默认使用 v3 拆分载荷格式（严格 JSON 元数据 + `<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>` + 原始 Markdown 设计），同时完整保留 v2 与旧版 v1 的重放兼容。[回执协议](references/blind-receipts.md) 说明确定性报告、原始证据、揭示前冻结与旧版重放。无需安装 Workflow。

评委独立核验证据，保留十二维判断、技术取舍和完整设计。脚本在揭示归属前生成报告并封存原始回执及摘要。旧批次沿用原协议，已锁定产物保持不变。共享工作区的盲审仍依赖只读约定和人工核验。

</details>

### 与原生 Trellis 入口的兼容边界

- ✅ **安全的原生交接**：`t3-tri-plan` 完成阶段 6（`activated`）且 `check-freshness` 通过后，原生 Trellis 的实现、检查与收尾步骤可以使用 `task.json`、`prd.md`、`design.md`、`implement.md`、`implement.jsonl`、`check.jsonl` 和 `planning-state.json`。
- ⛔ **不安全的原生恢复**：原生 `/trellis:dual-plan` 与 `/trellis:continue` 的新鲜度重路由无法理解三候选产物、`.tri-plan.lock`、`.pending.tx.json`、`active-run.json`、`review_baseline_sha256`、`design_revisions[]` 或 `activation_uncertain`。恢复或重新规划 tri-plan 任务时，始终使用 `/t3-tri-plan`。

## 验证与测试

在仓库根目录运行：

```bash
python3 -B plugins/t3-tri-plan/scripts/test-blind-v2.py
bash plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh
```

核心脚本：[`t3-tri-plan-state.pl`](scripts/t3-tri-plan-state.pl)（状态引擎）、[`blind-role.pl`](scripts/blind-role.pl)（匿名角色任务）与 [`lib/StrictJson.pm`](scripts/lib/StrictJson.pm)（严格唯一键 JSON）。

## 相关插件

| 插件 | 职责 |
| --- | --- |
| [T3 Workflow](../t3-workflow/README.md) | 模型设置面板、分支协调、Red/Blue TDD（`/t3-tdd-adversarial`）、自主模式与工作流报告 |
| [T3 CR Loop](../t3-cr-loop/README.md) | 代码审查轮次，提供本地停止、本地合并与 PR 三种出口 |
| [Yoyo](../../README_CN.md) | 一次安装全部三个插件，并说明任务如何在其间流转 |
