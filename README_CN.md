# Yoyo for T3 Code

**T3 Code 的多模型工程编排套件。** Yoyo 把一项改动从需求一路推进到 PR，每个角色用什么模型由你选择。在完整流程中，规划、实现、测试和审查由各自独立的 Agent 承担，交接有明确约定。

- **按角色选模型**。在对话旁边的本地 Web UI 中，为 15 个角色设置模型和推理强度，可用于单次任务、统筹线程、单个项目或所有项目。
- **规划、开发、审查**。三盲规划、Red/Blue 对抗 TDD，以及多模型会审的代码审查。
- **统筹**。你只需与一个分支统筹线程对话，由配对的后台调度器单独写入流程状态。可选的 Kerrigan 总台把所有统筹线程汇总到一个线程。
- **无人值守**。自主模式（夜间模式）需主动开启，它的决策可在本地面板中审计。
- **门禁与上限**。按定稿设计实现界面的任务，提 PR 前要通过视觉还原门禁。整机的编码 Worker 有并发上限，默认同时运行 3 个。
- **跨仓库协作**。可以把工作安排到另一个仓库，也可以询问占用端口或锁文件的统筹线程。
- **重试与清理**。从断点并发 Fork 多个模型并对比结果，还能审计已完成的任务仍占用的磁盘空间。

[English](README.md) · [新用户安装](#新用户安装) · [升级已有安装](#升级已有安装) · [按场景选技能](#按场景选技能) · [模型设置详解](plugins/t3-workflow/README.md#local-model-settings)

![T3 Workflow 本地模型设置面板，展示本次任务的模型、推理强度和继承来源](docs/images/t3-model-settings.png)

*面板会按浏览器的语言偏好顺序，选择排在最前的中文或英文。中文统一显示简体，两者都没有时显示英文。[查看英文版](README.md)。*

## 快速开始

### 新用户安装

需要 T3 Code 和至少一个能运行子任务的模型服务商，以及 Git、Bash、Perl 和 Python 3.9+。面板和工作流脚本只用 Python 标准库。

在准备长期存放 Yoyo 的目录里打开终端，执行以下命令，安装并检查全部三个插件。

```bash
(
  set -e
  git clone https://github.com/kenxcomp/yoyo.git
  cd yoyo
  for plugin in t3-workflow t3-tri-plan t3-cr-loop; do
    bash "plugins/$plugin/scripts/install-skills.sh"
    bash "plugins/$plugin/scripts/install-skills.sh" --check
  done
)
```

检查结果应有 15 行 `OK`，每行对应一个技能。安装脚本会在 `~/.agents/skills/` 下创建符号链接，请保留克隆的仓库目录。如需开启 Claude Code / Antigravity / Codex 进程级硬护栏——包含 `PreToolUse` 分层测试门禁（防误跑全量、同提交去重、异常含 `invocation-error` 错参自愈）与三端 `Stop` 流程汇报守卫（经 HMAC 任务绑定与单回合熔断拦截未汇报里程碑/PR/未确认唤醒与 outbox，不影响普通开发）——可在安装 `t3-workflow` 时附加 `--with-hooks`，或使用 `--hooks-only --test-gate-hooks` / `--hooks-only --reporting-hooks`（搭配 `--check`/`--uninstall`）独立装检卸且保留技能软链与第三方 hook（设置 `T3_FLOW_AUTO_DELIVER=0` 可随时关闭自动 `--deliver` 投递；自定义测试脚本可在仓库放 `.t3-test-policy.json` 或 `~/.config/t3-workflow/test-policy.json`）。在 T3 Code 里选择 **Restart agent session**，然后在自己的项目里试试这条指令。

> 用 `/t3-model-settings` 打开当前项目的模型设置。

面板默认在当前线程的 **Browser** 中打开新标签页。内置浏览器不可用时，技能会改用系统浏览器打开同一个本地面板。你也可以直接指定用系统浏览器打开。

保存模型设置后，用 `/t3-branch-coordinator` 启动任务。首次使用 Tri-Plan 或 CR Loop 时，按提示完成服务商授权。

### 升级已有安装

原来用上述脚本安装的用户，请先让在途任务按原协议结束，或保留原目录供它们使用。在原 Yoyo 仓库的干净 `main` 分支执行以下命令。原路径下的链接会自动跟随更新，重复安装只补齐缺少的链接。

```bash
(
  set -e
  git pull --ff-only origin main
  for plugin in t3-workflow t3-tri-plan t3-cr-loop; do
    bash "plugins/$plugin/scripts/install-skills.sh"
    bash "plugins/$plugin/scripts/install-skills.sh" --check
  done
)
```

如果之前还安装到了 `~/.claude/skills`，给两条安装脚本命令都加上 `--target "$HOME/.claude/skills"` 再执行一次。项目内安装沿用原来的 `--project <repo>`。完成后选择 **Restart agent session**。

遇到 `WRONG SOURCE` 表示链接仍指向另一份源码。要迁移时，先从原目录对相应插件和目标执行 `--uninstall`，再从新目录安装并检查。脚本会保留其他来源的链接、普通目录和 `~/.config/t3-workflow/model-settings.json` 中的偏好与预设。项目设置跟随目标项目的 Git 公共目录，重新克隆目标项目会产生新的项目范围。

### 只为这次任务换模型

假设你要改版结账页，想让两个模型各出一份设计稿。下面按图中的示例调整任务主持和设计师 B 的设置。

1. 在这项任务中打开面板，在「生效范围」里选择 **本次任务**。
2. 在 **统筹与交接** 里给 **任务主持** 选模型，再到 **界面设计** 调整 **设计师 B** 的推理强度。**设计师 A** 继续沿用全局默认值。
3. 点击 **保存更改**。设置从下一批新派发的 Agent 开始生效。运行中的 Agent 和当前批次的重试继续用原配置。

### 复用常用配置

- **15 个角色**。从统筹调度（`DISPATCHER`、`HOST`、`HANDOFF`）、界面设计、方案评审到开发、测试和代码审查，每个角色都能单独选择模型和推理强度。
- **4 种范围**。先设全局默认值，再按项目、项目组/统筹作用域（`groupScopeId`）或单次任务覆盖个别角色。同一项目的工作树共享项目配置。派发时明确指定的模型优先。
- **命名预设**。把整套配置存为「日常开发」或「发布前审查」，在其他项目里预览后再应用。单个角色也能随时恢复继承。

面板只监听本机回环地址，空闲 30 分钟后自动关闭。偏好和预设保存在本机，模型请求仍会发给你在 T3 Code 中授权的服务商。更换服务商后，重新打开面板即可刷新模型列表。

[多 Agent 架构](docs/agent-architecture.md)介绍了线程间的短消息交接、异常恢复与盲审边界。可用[离线回放和可选的本机统计](plugins/t3-workflow/references/observability.md)检查通信开销。

### 从安装到交付

安装后你只需与统筹的自由主窗口对话。与它配对的后台调度器负责派发每个批次并推进各阶段。

![Yoyo 安装后的业务交互泳道图，分为用户、自由主窗口、后台调度器、执行 Agent 和本机数据五条泳道。用户安装 Yoyo、配置模型并发起任务；主窗口建立项目组，完成需求访谈并确认范围与档位后提交契约命令；后台调度器派发批次，编排 Plan、Implement、CR & PR 三阶段或 Direct/Standard 单线程通道；决策门推回用户或自主模式；交付核验后主窗口汇报里程碑，用户验收合并、清理并复盘。](docs/images/yoyo-business-flow.svg)

*编号是常规顺序。琥珀色虚线表示本机数据读写和可选的统计。*

## 按场景选技能

[Yoyo 插件市场](.agents/plugins/marketplace.json)收录了 [T3 Workflow](plugins/t3-workflow)、[T3 Tri-Plan](plugins/t3-tri-plan) 和 [T3 CR Loop](plugins/t3-cr-loop)。可以单独用一个技能，也可以交给统筹线程串起各个阶段。

![Yoyo 工作流路由图。模型设置和设计交接进入分支统筹（自由主窗口），主窗口经强契约门禁将结构化命令提交给后台纯净调度器 t3-branch-dispatcher，再按任务档位路由到单线程通道或 Tri-Plan、红蓝对抗 TDD、CR Loop 三阶段流水线，并将决策与里程碑回传主窗口。收尾清理、自主模式和工作流报告位于流程外围。用户可以直接与统筹线程对话，也可以选用 Kerrigan 总台。](docs/images/yoyo-workflow-routing.svg)

*实线是统筹编排的路径。点线表示单独启动某个技能，以及可选的本机观测记录。琥珀色菱形是决策门，开启 `/t3-autonomous-mode` 后可自动处理。*

| 想做什么 | 从这里开始 | 工作方式 |
| --- | --- | --- |
| 写代码前先比较方案 | [`/t3-tri-plan`](plugins/t3-tri-plan) | 三个不同模型独立提案，裁判在不知道作者的情况下评选，定稿后再揭晓来源。需要已初始化 `.trellis/` 的项目。 |
| 统筹一个功能的交付 | [`/t3-branch-coordinator`](plugins/t3-workflow) | 自由主窗口：在任意分支建立或绑定项目组，负责需求访谈、UI 签收与确认卡片；通过强契约门禁将派发与阶段推进交给后台纯净调度器 `t3-branch-dispatcher` 在同一工作树中完成规划、开发与审查。 |
| 同时跟进多个统筹线程 | [`/t3-kerrigan`](plugins/t3-workflow/skills/t3-kerrigan/SKILL.md) | 可选。每台机器一个线程，不限仓库，集中展示本机所有统筹线程的里程碑和提问，转达你的回答，并分派新需求。 |
| 让测试独立于实现 | [`/t3-tdd-adversarial`](plugins/t3-workflow/skills/t3-tdd-adversarial/SKILL.md) | Blue 负责实现与单测，Red 在独立工作树中验证新旧业务行为。新增和修复用例验证先红后绿，保留场景验证前后均通过。 |
| 审查分支并修复问题 | [`/t3-cr-loop`](plugins/t3-cr-loop) | 首轮由多个模型独立完整审查，后续按实际改动和风险复核。默认在本地结束。 |
| 对结果不满意，打断点换多模型重试 | [`/t3-retry`](plugins/t3-workflow/skills/t3-retry/SKILL.md) | 冻结对话锚点与隐藏 Git 树快照，批量勾选多个模型并发 Fork（改代码自动隔离临时工作树），对比 Diff 采纳胜出结果，并将胜率与换模流向反哺 `/t3-insights` 和 `/t3-model-settings`。 |
| 排查通信开销与对比模型实测 | [`/t3-insights`](plugins/t3-workflow/references/insights.md) | 查看项目在本机记录的统计数据、UI/重试胜率与优化建议，不会修改设置。 |

第一次体验可以在有提交的功能分支上运行 `/t3-cr-loop`。规划和代码审查在首次运行时会分别引导你配置模型并授权服务商。要在本地合并，使用 `/t3-cr-loop-merge`。要推送并创建或更新 PR，使用 `/t3-cr-loop-pr`。

[**T3 Workflow**](plugins/t3-workflow) 还提供以下技能。用 `/t3-handoff` 交接已确认的设计，用 `/t3-task-cleanup` 清理任务创建的资源，也可以按你的选择删除任务自己的[工作树、本地分支与远程分支](plugins/t3-workflow/README_CN.md#删除已完成任务的工作树与分支)，用 [`/t3-coordinator-cleanup`](plugins/t3-workflow/references/coordinator-cleanup.md) 将已完成的统筹线程连同其名下全部资源一并退役，用 `/t3-autonomous-mode` 开启无人值守。只读命令 [`disk-audit`](plugins/t3-workflow/README_CN.md#构建产物与磁盘审计) 可以查看已完成的任务在磁盘上留下了什么。需求涉及另一个仓库时，统筹线程还可以[跨仓库安排工作](plugins/t3-workflow/references/cross-repo.md)：交给那里已有的统筹线程、新建一个，或由自己直接派发任务。端口或锁文件被本机另一个活跃的统筹线程占用时，它可以发起一次[对等询问](plugins/t3-workflow/references/peer-inquiry.md)：由占用方回答，只有证明资源已无人使用时才会释放。按已定稿设计实现界面的任务，在提 PR 前要通过[视觉还原门禁](plugins/t3-workflow/references/visual-gate.md)：由独立评审对照设计检查真实应用的截图。同时运行多个统筹线程时，可以选用 [`/t3-kerrigan`](plugins/t3-workflow/references/kerrigan.md)（Kerrigan 总台）：它在一个线程里汇总所有统筹线程的里程碑和提问，把你的回答原样带回，并将新需求转给合适的统筹线程。你仍然可以随时直接和任何一个统筹线程对话。本机的 [Native UI Bridge](plugins/t3-workflow/references/native-ui-bridge.md) 可以为 T3 Code 0.1.17 及以上版本的内嵌界面提供同样的数据和操作。内嵌界面需要另外的前端，没有它时一切照旧。自主模式默认关闭，开启后可以自动处理高风险决策，并将满足条件的 PR 合并到允许的目标分支。结束后，本地审计面板会按类别列出全部决策。你可以逐类确认、复制纠正提示词，或对某类决策选择“不再询问”，在当前项目或所有项目中生效。这类[长期授权](plugins/t3-workflow/references/standing-rules.md)可以随时撤销，不会合并 PR、执行破坏性 Git 操作或正式发布。

新建的本地三阶段任务默认沿用 Host 上下文。统筹根据容量、交接和恢复需要决定是否重建上下文。普通完整 TDD 任务有明确风险依据时，统筹可在[任务卡](plugins/t3-workflow/references/policy.md)中指定 `routine`。完整三盲锁案后可直接准备实施，首轮完整 CR 无阻塞或满足条件的局部修复复核通过后可进入终验。高风险、在途和未指定的评审沿用严格规则。范围外的中高优先级 Bug 由用户决定是否另建卡，同根因的其他位置一并说明。

本机所有仓库合计，默认最多同时运行 3 个编码 Worker，其余任务按顺序排队。可以用 `t3-policy.py wip` 为整机或单个项目调整[并发上限](plugins/t3-workflow/README_CN.md#编码-worker-的并发上限)。

[测试范围选择](plugins/t3-workflow/references/test-scope.md)支持聚焦本轮影响、核对任务验收和汇总版本发布前全模块的业务集成用例。已有项目运行器和授权边界继续生效。[测试要求随风险而定](plugins/t3-workflow/references/test-scope.md#tests-by-risk-class)：核心领域改动需要完整的 Red/Blue 契约测试；界面润色需要截图或交互证据，只有值得测试的逻辑才写单元测试。在 `ui-light` 审查档位中，只涉及测试的发现[定为 P3，不阻塞](plugins/t3-cr-loop/README_CN.md#风险档位)。UI 仅在确有方案选择时启动双模型比选。断点重试按需使用。

### 选择任务档位和模型方案

升级后原流程与已有角色配置继续生效。在 `/t3-model-settings` 中可以分别调整[任务档位](plugins/t3-workflow/references/policy.md)和模型方案。**Standard** 适合需要独立审查、又无需完整三阶段的任务。它在同一个任务线程中完成短计划、实现、验证和独立复审。**Auto** 保持原流程并给出建议，开启统计后可回放差异。Direct、Deep 和 Critical 可按风险与授权显式选择。

- **最佳表现**按角色能力排名。**最佳性价比**比较达到质量要求后每项验收通过的成本，包含重试。两套方案都按问题类型选择有证据支持的高性价比推理强度。也可以复制为**自定义**，再按自己的习惯修改、保存。
- 榜首不可用时置灰，并突出当前订阅内可用的候选。若服务商没有提供订阅信息，需要在本机确认覆盖范围。仅能在目录中看到模型不足以确认权益。统筹和新线程交接仅展示建议。
- 首次使用可向 Agent 说「用 `/t3-model-settings` 联网校准模型与推理强度，先给我预览」。[校准流程](plugins/t3-workflow/references/model-calibration.md)由宿主 Agent 查证公开资料。无可靠数据时保留空缺。可选的打开时检查和跟随新版本默认关闭，证据满 7 天或模型目录变化会提示重新校准。启用新版本需要授权。

### 查看项目的工作流报告

采集默认关闭。任务开始前，在模型面板的全局范围开启本机统计，或在统筹线程和执行线程运行 `t3-flow.py` 的环境里都设置 `T3_WORKFLOW_METRICS=1`。交接记录保存在本机，直接执行的任务可能不留记录，以前的任务也无法补采。诊断没有最低样本量要求。要查看实际 token 用量，需[导入服务商的用量记录](plugins/t3-workflow/references/observability.md#optional-local-collection)。

用 [`/t3-insights contributions --repo /path/to/project --days 14`](plugins/t3-workflow/references/contributions.md) 查看 Tri-Plan 主方案胜出与局部采纳、CR 共同和独有发现、事后确认的 P0/P1 漏检。三个插件一起安装后，独立运行和绑定工作流都沿用原有统计开关。实际用量、最终采用和事后漏检需要核实后补录，报告不会自动换模型。

用同一个本机账号运行 `/t3-insights project --repo /path/to/project --days 30`，查看近 30 天的报告。把 `project` 换成 `optimize` 可排查重试和失败，换成 `models` 可按模型查看已导入的用量。换成 `quality` 可查看独有发现、返工、反馈和影子评估。交付后统筹线程只会询问一次结果，[不回答则保持未知](plugins/t3-workflow/references/observability.md#delivery-feedback)。在 Yoyo 新开线程时，`--repo` 指向实际执行任务的项目。一次交付即可核对采集，5–10 个同类任务可开始找规律，比较策略时建议每组先积累 20–30 个样本。[样本建议](plugins/t3-workflow/references/insights.md)不代表统计保证。只有需要汇总所有项目时，才使用 `/t3-insights overview`。

## 旧版插件

原有的 8 个独立 Claude Code 和 Codex 插件已停止在本仓库维护。仍在使用旧插件的用户可以从[清理前的固定版本](https://github.com/kenxcomp/yoyo/tree/da52020af28471f368d3dfd75b444f838676404f)获取源码、安装说明和市场清单。

<details>
<summary>单独下载旧版插件市场</summary>

```bash
git clone https://github.com/kenxcomp/yoyo.git yoyo-legacy &&
  git -C yoyo-legacy switch --detach da52020af28471f368d3dfd75b444f838676404f
```

</details>

## 友情链接

- [LINUX DO](https://linux.do/)

**许可证** · MIT
