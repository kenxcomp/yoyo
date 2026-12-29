<div align="center">

# T3 CR Loop

**在 T3 Code 中原生运行的多模型代码审查：先收敛，再本地结束、合并或创建 PR。**

[![Version](https://img.shields.io/badge/version-1.4.5-c9ff5c?style=flat-square)](.codex-plugin/plugin.json)
[![Skills](https://img.shields.io/badge/skills-3-8f82ff?style=flat-square)](#三个独立技能)
[![T3 Code](https://img.shields.io/badge/T3_Code-native-16171d?style=flat-square)](#快速开始与安装)
[![Multi-Model Council](https://img.shields.io/badge/review-Multi--Model_Council-ffd27a?style=flat-square)](#多模型会审与收敛)
[![License](https://img.shields.io/badge/license-MIT-a5a7b2?style=flat-square)](.codex-plugin/plugin.json)

[English](README.md) · **简体中文**

[技能](#三个独立技能) · [快速开始](#快速开始与安装) · [会审与档位](#多模型会审与收敛) · [防护机制](#安全边界与防护机制) · [共享检出试点](#共享检出评审试点) · [测试](#验证与测试) · [审查规程](references/review-protocol.md)

</div>

![T3 CR Loop 路由图。主机发现、审查边界和风险档位建立审查状态；会审轮（initial-full、step-back）与单模型轮（incremental、confirmation-full）进入步骤 4 决策门（4h 规则门、4d 范围裁决、4r 已知风险、4c 熔断）以及修复测试回路；收敛后的 HEAD 只运行一次共享的步骤 8 最终完整验证门，再经 t3-cr-loop、t3-cr-loop-merge 或 t3-cr-loop-pr 收尾。](docs/images/t3-cr-loop-routing.svg)

T3 Code 原生的多模型代码审查收敛循环，从 `codex-cr-loop` v1.8.1 分叉而来，以避免冲突，并充分利用 T3 Code 的跨 provider 编排能力（`orchestrator_capabilities`、并行 `delegate_task`、原生 `pull_request_*` 工具和交互式提示）。三个技能共用一份权威的[审查规程](references/review-protocol.md)；各技能只负责自己的预检、步骤 8 中的模式专属动作和报告条目。

## 三个独立技能

| 技能 | 收敛之后 |
|---|---|
| `t3-cr-loop` | **在本地结束。** 不推送、不开 PR、不合并。 |
| `t3-cr-loop-merge` | **合并**到本地默认分支（`CR_MERGE_TARGET`）。感知工作树，从不推送。 |
| `t3-cr-loop-pr` | **自动变基**到最新的 PR 目标分支（默认开启）并追加 1 轮 `full` 确认，以显式的已审查 SHA refspec 推送（更新已有 PR 时使用变基前固定的 `--force-with-lease`），并通过 T3 Code `pull_request_*` 工具创建或更新 PR（回退到 `gh`）。 |

三种模式在结束、合并或推送前，都会在收敛后的 `HEAD` 上运行同一个共享的步骤 8 [最终完整验证门](references/review-protocol.md#step-8-shared--final-full-verification-gate-single-authoritative-definition)。启用了 T3 Workflow [视觉还原门禁](../t3-workflow/references/visual-gate.md)的任务，该提交还需要有效的视觉 PASS 或经批准的豁免。

## 快速开始与安装

### 方式一：把技能安装到 `~/.agents/skills/`（本地检出推荐）

```bash
bash plugins/t3-cr-loop/scripts/install-skills.sh
bash plugins/t3-cr-loop/scripts/install-skills.sh --check
```

然后在 T3 Code 中执行 **"Restart agent session"**，让三个技能（`t3-cr-loop`、`t3-cr-loop-merge`、`t3-cr-loop-pr`）出现在 `/` 和 `$` 菜单中。使用 `--project /path/to/repo` 安装到项目本地，使用 `--uninstall` 移除符号链接。

### 方式二：通过 `.agents/plugins/marketplace.json` 添加

将本仓库（`git@github.com:kenxcomp/yoyo.git`，ref `main`）添加为插件市场，稀疏路径为 `.agents/plugins` 和 `plugins/t3-cr-loop`。

### 首次运行

```text
Run t3-cr-loop on this branch.
Run t3-cr-loop-merge into local main.
Run t3-cr-loop-pr and open a PR.
```

单次调用覆盖：

```text
Run t3-cr-loop model=claudeAgent/claude-opus-5-6 effort=xhigh
Run t3-cr-loop council=antigravity/gemini-4-neon:xhigh,claudeAgent/claude-opus-5-6:max,codex/gpt-6.2-sol:high
Run t3-cr-loop single=codex/gpt-6.2-sol:high
Run t3-cr-loop reconfigure
```

模型不可用或 effort 取值无效时会显式失败——循环从不静默替换 provider 或模型。

## 多模型会审与收敛

安装 [T3 Workflow](../t3-workflow/README.md#local-model-settings) 后，打开 `/t3-model-settings` 并选择 **Code review**。为首轮审查选择一组模型，为后续轮次选择一个单模型评审。在下一轮审查前保存。首次设置和 provider 授权仍然适用。

| 轮次用途 | 评审方式 |
|---|---|
| `initial-full`（第 1 轮）、`step-back` | 通过 `delegate_task` 并行的多模型**会审** |
| `incremental`、`confirmation-full`、`post-rebase-confirmation` | **默认单模型评审** |

1. **动态主机发现**：调用 T3 Code `orchestrator_capabilities`（`omittedModels > 0` 时附带 `search`），检查已启用的 provider（`canRunChildTask == true`）、精确模型 ID，以及每个 provider 真实的 effort 选项键（Antigravity 为 `thought_level`，Claude 为 `effort`，Codex 为 `reasoningEffort`）。
2. **首次引导**（`~/.config/t3-cr-loop/config.json` 不存在或传入 `reconfigure` 时）：
   - 选择**默认单模型评审**及 effort（用于 `incremental`、第 2 轮 `confirmation-full` 和 PR 8.0 `post-rebase-confirmation` 轮；预推荐 `codex/gpt-6.2-sol`，`reasoningEffort: "medium"`）。
   - 多选 `initial-full`（第 1 轮）和 `step-back` 轮的**会审评审**（预推荐[首次引导默认值](references/edge-cases.md)中当前可用的模型，Antigravity、Claude 和 Codex 各一个，均为 high 强度）。
   - 选择**统一 effort**（取所选模型允许值的严格交集，从不静默截断）或**逐模型 effort**。
   - 只把用户确认过的设置持久化到 `~/.config/t3-cr-loop/config.json`（可被 `T3_CR_LOOP_CONFIG`、仓库 `.t3-cr-loop.json` 和单次调用参数覆盖）。
3. **单次调用覆盖**：见[首次运行](#首次运行)。

### 风险档位

通过 `CR_LOOP_TIER=high-risk|standard|ui-light`、`init --tier` 或 `knobs.tier` 选择档位。显式设置的 `CR_LOOP_ROUND_CAP`/`CR_LOOP_MAX_ROUNDS`/`CR_LOOP_MAX_CYCLES` 仍然优先。

| 档位 | 典型用途 | `ROUND_CAP` | `MAX_ROUNDS` | `RISK_PROMPT_ROUND` |
|---|---|---|---|---|
| `high-risk` | 默认严格上限 | 3 | 8 | 2 |
| `standard` | 日常产品功能 | 2 | 6 | 2 |
| `ui-light` | 轻量 UI 改动 | 2 | 4 | 2 |

在 `ui-light` 中，只涉及测试的发现一律为 P3。如果评审仍把它报为 P2，并标记了 `[test-only:<kind>]`，`finish` 会在满足固定条件时将其降为 P3；只要该轮有评审报告过 P0 或 P1，就不会降级。账本和报告会同时显示两个严重度。具体条件见[防护机制](#安全边界与防护机制)第 8 项。

### 审查范围与收敛

新的例行统筹任务可以在首轮前选择 `init --routine --tier standard`（或 `ui-light`）。状态机记录实际轮次。在一次完整且干净的首轮会审之后，或在一次附带聚焦证据、经独立验证的本地修复之后即可结束。所有最终检查仍然适用。已有任务、独立运行的默认配置和高风险工作保持严格策略。详见[审查规程](references/review-protocol.md#step-2--state-setup)。

对于当前改动之外已确认的中/高级缺陷（包括同一根因的其他位置），询问用户是否另建任务卡。合并重复根因，并保持当前修复有界。自主模式下的范围裁决从不授权创建任务卡。

## 安全边界与防护机制

子评审委托以 `role: "review"`、`mode: "async"` 和 `isolation: "shared"` 运行。与 CLI `codex exec --sandbox read-only -c project_doc_max_bytes=0` 不同，T3 `delegate_task` 不提供操作系统级只读沙箱，也不会阻止 provider 启动时加载工作区内的 `AGENTS.md`/`CLAUDE.md`。因此 `t3-cr-loop` 改为强制执行以下机制：

| # | 防护 | 保证什么 | 入口 |
|---|---|---|---|
| 1 | 基线固定规则 | 规则来自基线提交；工作区规则视为不可信内容 | `git show <BASE_SHA>:<path>` |
| 2 | 规则门（`4h`） | 删除/改写/二进制/符号链接/gitlink 规则改动以 `VERDICT=needs-human` 阻断 | `scripts/review-rules.sh`、`ack-rules` |
| 3 | 严格 JSON + `tree_fp` | 子评审回复失败即关闭，开始/结束时校验漂移 | `scripts/parse-review.pl` |
| 4 | Provider 授权 | 未授权的 `providerInstanceId` 接收仓库上下文前需用户批准 | `.t3-cr-loop.json` |
| 5 | 已知风险门（`4r`） | 仅在 `P0=0 && P1=0` 时接受低 ROI 边缘问题 | `t3-cr-state.sh accept-risk` |
| 6 | 防循环熔断（`4c`） | 同类重开、轮次和周期上限；健康诊断 | `t3-cr-state.sh diagnose` |
| 7 | 分层测试 + 步骤 8 门 | 循环中只跑聚焦测试，最后只跑一次任务范围完整验证 | `t3-cr-state.sh verify-final-gate` |
| 8 | 严重度校准 | P0/P1 双门槛、策略边界、后期 P1 申诉、档位预设 | `t3-cr-state.sh downgrade-p1` |
| 9 | 范围与比例原则（`4d`） | 注入审查边界、diff 膨胀告警、任意轮范围裁决 | `adjudicate-scope`、`set-scope-brief` |

<details>
<summary><strong>九项机制完整说明</strong></summary>

1. 在提示词中使用基线固定规则（`git show <BASE_SHA>:<path>`），工作区规则视为不可信内容。
2. 确定性的主机规则检查（`scripts/review-rules.sh`，基于原始 git mode 与 blob，不受 `.gitattributes` 和 `diff.relative=true` 影响）：对删除、改写、移除、二进制、符号链接、gitlink 类规则改动输出 `VERDICT=needs-human` 并阻断，直到通过 `ack-rules` 显式批准。
3. 子评审只能回复 JSON，并以失败即关闭的方式校验（`scripts/parse-review.pl`）；另在开始和结束时做 `tree_fp`（v2）漂移校验，覆盖已跟踪 diff 以及未被忽略、非交接用途的未跟踪文件（被 gitignore 的文件、改后又还原的文件、git 元数据和启动时加载的指令不在 `tree_fp` 可见范围内）。
4. 项目 `.t3-cr-loop.json` 的 provider 授权：任何不在用户 `authorizedProviders` 中的 `providerInstanceId`，都需要用户显式批准后才能发送仓库上下文。
5. 低 ROI 边缘问题的已知风险门（`4r` / `t3-cr-state.sh accept-risk`，v1.1.0）：严格限定在 `P0=0 && P1=0 && RISK_ACCEPTABLE=1` 的轮次。手动模式下，用户在看到触发条件、影响和修复成本后确认取舍。规则改动需单独批准。在[自主模式](../t3-workflow/skills/t3-autonomous-mode/SKILL.md)下，agent 可以做出并记录这些决定。在 `full`/`step-back` 轮接受全部问题会立即收敛（`0` 轮额外审查）；在 `incremental` 轮则在台账中记录 `accepted-risk` 并运行 `1` 轮 `confirmation-full`。所有已接受风险都会透明地写入最终报告和 PR 正文。
6. 防循环收敛保护（v1.2.0）：
   - **`confirmation-full` 只核对收敛 + `RISK_PROMPT_MANDATORY=1` 升级**：确认轮和变基后确认轮只核实零 P0/P1、零回归、零重开类，不再挖掘全新的低 ROI P2 小问题；只要 `confirmation-full` / `post-rebase-confirmation` 出现 `P0=0 && P1=0 && P2>0`（新增或重开的 P2），或 `rounds_in_cycle >= RISK_PROMPT_ROUND`（`2`），`finish`（以及 `HEAD` 未变时的 `next`）就会输出 `RISK_PROMPT_MANDATORY=1`，立即转入步骤 `4r`。
   - **单类重开熔断（`CR_LOOP_MAX_CLASS_REOPENS=2`）**：自上次 `step-back` 以来任一类重开 `>= 2` 次，立即升级为结构性 `step-back`（禁止逐调用点 `guard` 补丁），或以 `STOP_REASON=class-reopen-exhausted` 停止。
   - **每周期总轮次硬上限（`CR_LOOP_MAX_ROUNDS=8`）+ 分支级跨周期硬上限（`CR_LOOP_MAX_CYCLES=2`）+ `diagnose`**：限制失控周期（`STOP_REASON=max-rounds-reached` / `STOP_REASON=max-cycles-reached`；普通 `reset` 保留分支周期历史，只有人工执行 `reset --ack-split-or-redesign --reason "..."` 才会清除），通过 `t3-cr-state.sh diagnose` 输出根因健康表，并在步骤 `4c` 禁止惯性的“再来一次 step-back”或第 3 周期重启建议。
7. 分层测试策略、脚本强制的步骤 8 门和冷热参考拆分（v1.3.0）：
   - **中间例行修复轮（`5b`）**：只运行本轮 diff 直接影响的最小聚焦测试（共享逻辑未触及平台专属文件时只用一个主开发平台），提交前必须通过；中间轮跳过完整任务测试、跨平台模拟器、完整构建和全仓 lint。
   - **结构性 `step-back` 轮（`4s`）**：运行受影响层的模块边界测试和步骤 `5c` 回归保护，提交前必须通过。
   - **收敛后的最终完整验证门（步骤 8，由 `t3-cr-state.sh verify-final-gate` 强制）**：校验工作区干净、固定的 `HEAD == LAST_REVIEWED_HEAD`、已记录收敛（`CONVERGENCE_RECORDED=1`，含 `POST_REBASE_CONFIRMED=1`）以及范围限定的 `git diff --check "$BASE_SHA...$HEAD"`，然后在最终收敛的 `LAST_REVIEWED_HEAD` 上**只运行一次**任务范围完整验证（完整测试 + 跨平台测试/构建 + lint）；任何代码修复都会推进 `HEAD`，并且必须回到步骤 3 重新收敛。门禁前的检查使用 `--allow-superseded-run`：旧提交遗留的受管运行只会被报告，由随后的解锁操作结束；其他各处检查遇到任何活动运行仍会拦截。
   - **热路径 / 冷路径拆分**：主 `review-protocol.md` 和 `SKILL.md` 只承载精简热路径（默认提示词上下文缩小约 60%），罕见或恢复分支（`4h`、`4r`、`4c`、`5a`、崩溃恢复、会审合并、PR 变基/强推/`gh` 回退）放在按需读取的 `references/edge-cases.md` 和 `references/pr-fallback-and-recovery.md` 中。
8. 务实的严重度校准、升级版 `4r` 与 PR 风险档位预设（v1.4.0）：
   - **严格的正向 P0/P1 双门槛评分，默认降级**（`write_prompt` `WHAT TO REPORT`）：每个 `P1` 必须同时满足 (a) 可在正常用户/API 路径上复现，不依赖狭窄的时序交错或刻意构造的主机环境，以及 (b) 造成实质功能失败、契约破坏或错误的持久状态——任一不满足即默认归为 `P2`/`P3`（例如狭窄竞态、失败即关闭且零错误写入的可重试边缘情况、平台/OS API 限制、不破坏功能的 UX/文案不精确）。
   - **类级策略边界豁免**（`accept-risk --scope-boundary "<policy>"`）：在 `ledger.md` 中记录显式的 `[policy-boundary: ...]`，并指示评审不要因为仍处于该零错误写入策略边界内的另一种子规则组合而重开已接受的类。
   - **后期 P1 降级申诉**（`t3-cr-state.sh downgrade-p1`，严格要求 `P0=0 && rounds_in_cycle >= 3`，绑定指纹/HEAD/基线/树/reflog，只接受用户显式确认）：把用户确认评级过高的 P1 在 `ledger.md` 中改为 P2，并直接转入步骤 `4r`（`RISK_ACCEPTABLE=1` + 新的 `RISK_FP=`）；只读的 `diagnose` 也会在步骤 `4c` 中提示该选项。
   - **PR 风险档位预设**（`CR_LOOP_TIER=high-risk|standard|ui-light`、`init --tier` 或 `knobs.tier`）：`high-risk` 保持 `ROUND_CAP=3, MAX_ROUNDS=8, RISK_PROMPT_ROUND=2`；`standard`（日常产品功能）设为 `ROUND_CAP=2, MAX_ROUNDS=6, RISK_PROMPT_ROUND=2`；`ui-light` 设为 `ROUND_CAP=2, MAX_ROUNDS=4, RISK_PROMPT_ROUND=2`（`RISK_PROMPT_MANDATORY=1` 从第 2 轮起——以及在 `confirmation-full` / `post-rebase-confirmation` 上——提前把剩余 P2 汇总进步骤 `4r`，同时在增量 `accept-risk` 之后仍强制 `confirmation-full`）；显式设置的 `CR_LOOP_ROUND_CAP`/`CR_LOOP_MAX_ROUNDS`/`CR_LOOP_MAX_CYCLES` 仍然优先。
   - **只涉及测试的发现**（没有生产缺陷）：在 `ui-light` 中一律为 P3。在 `standard` 和 `high-risk` 中同样为 P3；如果明确指出测试未验证到的核心业务或数据安全行为，则为 P2。破坏真实数据或外部系统的测试，在所有档位都按实际损害定级。在 `ui-light` 中，如果评审用 `[test-only:<kind>]` 标记了某个 P2，所有位置都是已跟踪的测试文件，没有提到其他文件，且没有字段命中固定的矛盾词表，`finish` 也会自行把它降为 P3。引擎信任该标记，不判断句子含义，因此用词表之外的说法描述产品故障的已标记发现也会被降级。没有标记时，只有少数固定表述符合条件。只要该轮有评审报告过 P0 或 P1，就不会降级。`RECLASSIFIED=[...]`、账本和报告都会显示两个严重度。
9. 防过度工程与审查边界防护：
   - **一等公民的审查边界注入**（`init/prepare --scope-brief|--scope-brief-file`、`set-scope-brief`）：把分支范围、非目标和威胁模型持久化到 `$STATE_DIR/scope-brief.md`，并连同用户确认的 `$STATE_DIR/scope-whitelist.md` 边界一起注入每轮 `prompt.md` 的顶部附近，要求越界建议只能放在 `out_of_scope[]` 中。
   - **比例原则红线与 diff 膨胀告警**：指示评审在复杂度超过实际收益时，不要求引入重型解析器、自定义锁或推测性的对抗加固；当增量修复 diff 膨胀（相对第 1 轮 `>= 1.5x` 且 `+200` 行）时，`finish` 输出建议性的 `BASELINE_DIFF_LINES`/`CURRENT_DIFF_LINES`/`DIFF_BLOAT_RATIO`/`DIFF_BLOAT_WARNING` 指标。
   - **任意轮次的范围/严重度争议裁决门**（`adjudicate-scope (--user-confirmed | --autonomous-session <SESSION_ID>)`，或在用户设有[长期授权](../t3-workflow/references/standing-rules.md)时使用 `--standing-decision`）：允许主机在任意轮次（单模型或会审，`P0`/`P1`/`P2`）把越界或不成比例的阻断问题升级，由用户显式裁决为 `out-of-scope`（写入 `scope-whitelist.md` 并在台账中留下 `scope-excluded` 审计）、`downgrade-to-risk` 或 `must-fix`——手动模式下缺少 `--user-confirmed` 即失败关闭；在可选的 `/t3-autonomous-mode` 中则以高风险类别（`cr-4d-scope-adjudication`）透明审计，并记录完整的 `availableOptions[]`。

</details>

## 共享检出评审试点

[派发规程](references/review-protocol.md#3b-prepare--dispatch-parallel-delegate_task-reviewers)支持一种可选的短任务派单，适用于共享同一可信本地插件和同一检出的原生评审。现有的 Bash、Perl 和 Git 即可满足。旧版或非共享安装仍可使用内联提示词。ACP 仍直接发送准备好的文件。

```bash
# After prepare and claim-slot, send stdout as the native task.
perl "$PLUGIN_ROOT/scripts/t3-cr-context.pl" card "$ROUND_DIR" "$PARENT_THREAD_ID" "$CLIENT_REQUEST_ID"
# Before leaving the checkout, render only this run's consecutive review rounds.
perl "$PLUGIN_ROOT/scripts/t3-cr-report.pl" "$PARENT_THREAD_ID" "${ROUND_DIRS[@]}"
perl "$PLUGIN_ROOT/scripts/t3-cr-report.pl" --index "$PARENT_THREAD_ID" "${ROUND_DIRS[@]}"
```

仅在同一工作区、可信安装路径及 Git 状态均可读时试用短派单。子线程按摘要读取原轮次提示词和台账，增量轮可按需展开历史修复建议。摘要或工作区不符时停止并按原规程恢复。报告按轮次列出参与和缺席的评审、结论与问题编号，保留原有裁决、风险审批和最终完整验证。脚本不创建仓库文件，不触发清理。

> [!NOTE]
> **已知路径限制。** Git 公共目录（common directory）路径含中文时，曾在 `finish` 阶段复现结果文件缺失，内联派发同样会出现。请按评审错误处理。含中文字符的关联工作树配合纯 ASCII 公共目录时，独立测试可以通过。

<details>
<summary><strong>卡片读取器与报告索引如何工作</strong></summary>

评审运行卡片中的 `read` 命令。增量审查保留类 ID、模式、实例、预防措施、备注和最新修复；更早的修复建议和既有问题可通过 `expand` 获取。完整审查保留全部问题历史。读取器会从两种视图中移除部分批准文本和缺席 provider 的细节，并依据原始轮次记录区分修复建议和作者备注。请在整个运行期间保留这些记录。出现不一致时需要[恢复](references/edge-cases.md#review-references)。

Markdown 表对包含末尾换行在内的规范索引字节计算哈希。索引会核对已记录的 slot 摘要和事务副本，重新校验合并计数，并对当前归档文件计算指纹以供比对。请把摘要与任务回执一起保存。它无法认证收集之前发生的编辑，也不能替代原始会审决定。当后续轮次开始、HEAD 变化、或记录的基线 ref 移动或消失时，报告会把结论标记为历史结论。风险决定、实际测试、门禁结果和交付证据需另行记录。两个工具都只写 stdout，证据保留在现有分支状态中，直到手动清理。

</details>

## 验证与测试

在仓库根目录运行回归测试：

```bash
bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh
bash plugins/t3-cr-loop/scripts/test-t3-cr-context.sh
```

核心脚本：`scripts/t3-cr-state.sh`（状态机与门禁）、`scripts/review-rules.sh`（规则检查）、`scripts/parse-review.pl`（严格 JSON 校验）、`scripts/t3-cr-context.pl` 和 `scripts/t3-cr-report.pl`（共享检出试点）。

## 相关插件

- [T3 Workflow](../t3-workflow/README.md) —— 模型设置面板、分支统筹、红蓝对抗 TDD 和自主模式。
- [T3 Tri-Plan](../t3-tri-plan/README.md) —— 独立提案、盲评和设计审查。
- [Yoyo for T3 Code](../../README_CN.md) —— 三个插件的安装方式和完整工作流指南。

**许可证** · MIT
