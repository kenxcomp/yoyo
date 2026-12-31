# T3 Workflow

**在 T3 Code 中统筹多模型工程协作，从需求一路推进到 PR，每个角色用什么模型由你决定。**

[![Version](https://img.shields.io/badge/version-1.11.0-c9ff5c?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)
[![Skills](https://img.shields.io/badge/skills-11-8f82ff?style=flat-square&labelColor=16171d)](#概览)
[![T3 Code](https://img.shields.io/badge/T3%20Code-plugin-ffd27a?style=flat-square&labelColor=16171d)](../../README_CN.md)
[![Python](https://img.shields.io/badge/python-3.9%2B-a5a7b2?style=flat-square&labelColor=16171d)](#本地模型设置)
[![License](https://img.shields.io/badge/license-MIT-a5a7b2?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)

[English](README.md) · **简体中文**

[概览](#概览) · [快速开始](#快速开始与安装) · [模型设置](#本地模型设置) · [分支统筹](#分支统筹与执行档位) · [观测](#观测持久状态与自主模式) · [验证](#验证与测试) · [相关插件](#相关插件)

![T3 Workflow 路由图：控制与入口、可选的 Kerrigan 总台、项目组控制面、执行与恢复通道，以及治理与观测](docs/images/t3-workflow-routing.svg)

<sub>绿色为统筹主控路径，紫色为后台与并行工作，琥珀色为观测、反馈与 ◆ 决策门。分组流程状态只由后台调度器写入，主窗口只提交强契约命令。</sub>

用 `/t3-model-settings` 为 T3 Code 中的每个角色选择模型与推理强度。同一套设置会延续到 [T3 Tri-Plan](../t3-tri-plan) 和 [T3 CR Loop](../t3-cr-loop)。可以[安装整套插件](../../README_CN.md#快速开始)，也可以[只安装本插件](#快速开始与安装)。

## 概览

T3 Workflow 是 Yoyo 的控制与交付层。

- **统筹**。每个项目组由两个线程配对：统筹线程与你对话，后台调度器是分组流程状态的唯一写入者。可选的 [Kerrigan 总台](references/kerrigan.md)在一个线程里展示本机所有统筹线程。
- **交付**。15 个角色的模型设置、设计交接、Red/Blue TDD、断点重试，以及有定稿设计的任务在提 PR 前的[视觉还原门禁](references/visual-gate.md)。
- **治理**。需主动开启、附带审计面板的[自主模式](#自主--夜间模式)，以及整机的[编码 Worker 并发上限](#编码-worker-的并发上限)，默认 3 个。
- **协作与维护**。[跨仓库安排工作](references/cross-repo.md)、统筹线程之间的[对等询问](references/peer-inquiry.md)、任务清理、只读的[磁盘审计](#构建产物与磁盘审计)、统筹线程退役和工作流报告。

| 技能 | 作用 | 何时使用 |
| --- | --- | --- |
| [`t3-model-settings`](skills/t3-model-settings/SKILL.md) | 覆盖整个工作流的本地模型、推理强度、预设与个人对比校准编辑器。 | 为单个任务、线程、项目或全部项目按角色选择服务商、模型和推理强度。 |
| [`t3-handoff`](skills/t3-handoff/SKILL.md) | 把定稿的设计或方案交给统筹线程，必要时新开线程。 | UI 设计或方案已在其他本地 Agent 中签收，需要转为受治理的 T3 任务。 |
| [`t3-branch-coordinator`](skills/t3-branch-coordinator/SKILL.md) | 自由主窗口：在任意分支建立或绑定项目组，澄清范围，提交契约命令并汇报里程碑与决策。 | 从需求访谈到交付，统筹一个功能或发布分支。 |
| [`t3-branch-dispatcher`](skills/t3-branch-dispatcher/SKILL.md) | 专用后台状态机调度器：分组 `t3-flow-v1` v2 记录的唯一写入者，负责 HOST 批次、静默推进阶段、交付校验与清理/结算。 | 与统筹线程的项目组 1:1 配对，无需手动启动。 |
| [`t3-tdd-adversarial`](skills/t3-tdd-adversarial/SKILL.md) | 在不同工作树中分离实现与测试，并逐项验证先红后绿。 | 已激活的任务需要被独立验证的实现。 |
| [`t3-retry`](skills/t3-retry/SKILL.md) | 双维断点（上下文锚点 + Git 快照）、隔离的多模型批量 Fork 重试、采纳与对比指标。 | 对结果不满意，想从同一断点换多个模型对比。 |
| [`t3-insights`](skills/t3-insights/SKILL.md) | 读取本机工作流统计与 UI/重试对比，并给出改进建议。详见[工作流报告](references/insights.md)。 | 复盘通信开销、重试、审查者贡献和模型用量。 |
| [`t3-task-cleanup`](skills/t3-task-cleanup/SKILL.md) | 收尾时先核验归属，再删除子工作树、临时分支和构建产物。任务自己的[工作树与分支](#删除已完成任务的工作树与分支)只在你选择后才删除。 | 任务已合并且测试全绿，需要清理任务资源。 |
| [`t3-coordinator-cleanup`](skills/t3-coordinator-cleanup/SKILL.md) | 检查单个统筹线程及其全部工作线程、调度器、会话与项目组，列出所有阻塞项或完整 Dry-Run，经你确认后逐步退役。也可以删除其工作线程的[工作树与分支](#删除已完成任务的工作树与分支)。详见[契约](references/coordinator-cleanup.md)。 | 一个版本或功能已经完成，整个统筹线程可以收尾。 |
| [`t3-kerrigan`](skills/t3-kerrigan/SKILL.md) | 可选的统一总台。每台机器一个线程，集中展示本机所有统筹线程的消息，转达你的回答，并分派新需求。详见[契约](references/kerrigan.md)。 | 同时运行多个统筹线程，想在一处跟进。 |
| [`t3-autonomous-mode`](skills/t3-autonomous-mode/SKILL.md) | 无人值守时代为决策，并记录备选项与风险。打开本地审计面板，逐类确认决策，并管理可撤销的[长期授权](references/standing-rules.md)。 | 需要夜间或无人值守执行，或不想再被反复询问某类决策。默认关闭。 |

## 快速开始与安装

在 Yoyo 仓库目录运行以下命令，把十一个技能链接到 `~/.agents/skills/`。

```bash
bash plugins/t3-workflow/scripts/install-skills.sh
bash plugins/t3-workflow/scripts/install-skills.sh --check
```

在 T3 Code 里选择 **Restart agent session**，然后在项目中试试 `/t3-model-settings`。

| 需求 | 命令或参数 |
| --- | --- |
| 只为单个项目安装 | 两条命令都加 `--project /path/to/repo`。 |
| 为其他 Agent 安装 | 两条命令都加 `--target "$HOME/.claude/skills"`。 |
| 移除链接 | 对同一目标执行 `--uninstall`。 |
| 启用进程级护栏 | 加 `--with-hooks`，安装 `PreToolUse` 测试门禁 hook 与 `Stop` 汇报 hook。 |
| 单独管理某一类 hook | `--hooks-only --test-gate-hooks` 或 `--hooks-only --reporting-hooks`，可搭配 `--check` 或 `--uninstall`。 |

hook 的具体作用、`T3_FLOW_AUTO_DELIVER=0`，以及 `.t3-test-policy.json` 或 `~/.config/t3-workflow/test-policy.json` 中的自定义测试脚本，见[整套插件的快速开始](../../README_CN.md#快速开始)。

如需把 15 角色的设置文件干净地回退到 14 角色旧版，请先排空进行中的分组任务，再运行 `python3 -B plugins/t3-workflow/model-settings/panel.py downgrade-role DISPATCHER`。可选传入 `--capabilities "$CAPS_JSON"` 以保留经实时验证的跟随角色；不传时，跟随角色会安全转为自定义，并保留已保存的模型。

## 本地模型设置

在本机 T3 Code 中，`/t3-model-settings` 会在当前线程的 **Browser** 里新开一个标签页，不影响已有标签页。如果 Agent 浏览器访问被禁用或预览失败，技能会改用系统浏览器。你也可以直接要求使用系统浏览器，或只要一个私有链接。远程主机使用仅链接模式，链接只能在运行面板的主机上打开。

![模型设置中文界面：为结账页改版任务设置了两个任务级覆盖](../../docs/images/t3-model-settings.png)

- **15 个角色、4 级范围与 UI 设计方式。** 可为单个任务、统筹线程、项目或全部项目，按角色选择模型与推理强度，然后选择 **Save changes**。在「**界面设计**」阶段还可选配 `/t3-branch-coordinator` 的 UI 出图方式：**双模型并行对比**（T3 内派发 `UI_A`/`UI_B`，默认）或 **外部 Harness 设计 + `$t3-handoff` 交接**（统筹输出含代码上下文、已拍板决策、可选附加要求与预填 `$t3-handoff` 回传命令的可复制提示词，待外部定稿带 `UI_SIGN_OFF=completed` 交回后直接跳过双模型进入派卡）。下一个批次即会采用新选择，包括同一任务后续的阶段和审查轮次。正在运行的 Agent 会沿用原模型完成。
- **实时目录。** 面板在打开时列出 T3 Code 中可用的模型与推理选项。更换服务商后重新打开即可刷新列表。
- **预设。** 用 **Save as preset** 在多个项目间复用一套配置。应用到所选范围前可先预览；对某个角色选择 **Reset** 即恢复继承。
- **语言。** 面板按浏览器首选语言顺序匹配，第一个英文或中文条目生效。所有中文变体都显示简体中文，其他语言回退到英文。切换浏览器语言不会丢失草稿和预设预览；若浏览器未通知语言变化，请先保存再刷新。
- **本地且私有。** 需要 Python 3.9+（仅标准库）。启动器使用随机回环端口和私有浏览器链接，空闲 30 分钟后自动停止。偏好与预设保存在 `~/.config/t3-workflow/model-settings.json`。

<details>
<summary><strong>范围键、优先级与选择回执</strong></summary>

项目键使用规范化的 Git 公共目录，因此关联工作树共享偏好。线程键和任务键还会包含统筹线程与唯一任务标识。任务级设置必须同时提供统筹线程 ID 和任务 ID。完整的显式 ID 对会取代无关的继承工作流卡片及其固定项；与显式提供的卡片冲突或只提供部分 ID 对时，会停止派发。清空该层即可从本地存储中移除。

按角色的优先级依次为：显式调用、任务、线程、本地项目、原生仓库配置、面板全局，最后是原生用户配置或内置默认值。Plan 与 CR 仍需原生初始化和服务商授权，它们的文件对面板而言是只读输入。

任务卡会保留范围 ID 和显式固定项。每个新批次在启动前解析最新的继承选择。并行槽位与重试共享一份不可变的选择回执，位于 `~/.config/t3-workflow/model-batches/`，按项目、线程、任务和批次区分。回执记录所选服务商、模型、推理强度和时间。重试推荐分配时会重新核对原路由、版本、订阅和授权；若资格发生变化，重试会暂停并保留原选择。回执并不能证明服务商实际执行了请求。下一次空闲的阶段切换可能会更换子线程的 Host。

</details>

<details>
<summary><strong>旧版状态、命令行用法与面板测试</strong></summary>

旧版工作流状态和 `T3_MODEL_SNAPSHOT` 会被当作范围提示。早期版本不区分固定项与默认值；恢复旧任务时，只用 `--override` 带入明确确认过的选择，并尽量使用原面板任务 ID。T3 handoff 只在启动时参考新线程角色。

[技能](skills/t3-model-settings/SKILL.md)会调用 T3 的浏览器工具。在 shell 中直接运行 `panel.py open` 会使用系统浏览器；`--t3-preview` 返回供 `preview_open` 使用的私有 JSON（含 `environment-port` 目标），`--no-browser` 只返回私有链接。请保持完整的回环 URL。

运行 `python3 -B -m unittest discover -s plugins/t3-workflow/model-settings` 验证设置与原生适配器。用 Node.js 22.7+ 运行 `node --test plugins/t3-workflow/model-settings/test_i18n.mjs` 检查浏览器语言选择与翻译标签。面板本身不需要 Node.js。

</details>

### 档案与校准

Best Performance（最佳性能）按每个角色实测的峰值采纳率排序；Best Value（最佳性价比）以含重试在内的单次采纳成本最低为目标。两者都会按问题类型优化所支持的推理强度。首次使用前请[用公开证据刷新](references/model-calibration.md)。先预览版本、资格、订阅和推理强度差异，再应用到所选范围，或复制为 Custom。

- **首次联网授权、直接写入缓存与后续静默查询。** 首次联网查询前（`webConsent: "unasked"`），Agent 会先征询你的授权；授权后，后续手动或自动刷新均可静默联网，校验通过后直接写入本机推荐缓存（不改动你的 `Custom` 或固定配置，是否选用推荐完全由你在面板决定），且随时可撤销或改回离线。
- **查后主动通知（`notifyOnRefresh`，默认开启）。** 每次联网查询结束后（含静默刷新），Agent 会主动向你汇报最新内容、相对旧版的变化以及完整公开参考链接与核验日期；关闭该开关后仅跳过后台静默检查的主动通知（手动刷新仍汇报结果）。
- **自定义优先 / 排除参考来源。** 可在面板 UI 或通过 `python3 -B plugins/t3-workflow/model-settings/panel.py research {show|set-consent|set-notify|add-ref|remove-ref|exclude-ref|unexclude-ref|set}` 自由配置你信任的排行榜或个人基准（支持公开 HTTPS 链接或名称，如 `https://arena.ai/leaderboard`、`https://agentduel.com/leaderboard` 等），并排除你不采信的基准。
- **按厂家自动识别与手动兜底。** 已在 T3 Code 启用的服务商会自动识别为可用，无需逐一勾选；若某厂家仅用按量 API 可在面板一键排除，未上报状态的厂家也可按厂家手动确认兜底。

仅出现在实时目录中并不代表已有订阅权限。统筹线程与 handoff 仅作参考。打开时检查、跟随未来的有效版本和本地统计都需要主动开启。被跟随的推荐若不可用，会暂停该角色的新批次。可在面板中恢复之前的固定选择，或通过校准 CLI 回滚独立的证据版本。

## 分支统筹与执行档位

`/t3-branch-coordinator` 是 **自由主窗口**：先查代码再按需求清晰度与风险自适应开展[设计树需求访谈](references/requirement-interview.md)（仅明确且低风险的小修直接放行或极简追问，高风险小改仍收敛未决数据/兼容/回滚决策，`$t3-handoff` 外部定稿仅核验缺口与代码冲突），负责 UI 签收与确认卡片，维护只读看板，并掌管自主模式策略与审计。它从不写入流程状态，而是向配对的后台 **`t3-branch-dispatcher`** 提交强契约命令；后者是分组 `t3-flow-v1` v2 记录和 HOST 批次的唯一写入者，并静默推进已授权的阶段。

[执行策略](references/policy.md)沿用同样的四级范围继承，单独保存在 `~/.config/t3-workflow/strategy.json`。风险下限在启动前生效。

| 档位 | 执行内容 |
| --- | --- |
| **Direct** | 小而低风险的改动直接进入实现与验证。 |
| **[Standard](references/standard.md)** | 单一 Host 上下文：短计划、按风险测试和独立审查检查点。 |
| **Deep** / **Critical** | 完整三阶段：Tri-Plan、Red/Blue TDD 和 CR Loop。 |
| **Auto** | 只做影子对比。未配置的任务保持原路由。 |

较大的任务会复用同一个工作树并保留 Host 上下文，除非统筹线程请求恢复或 Host 选择发生变化。

```text
t3-branch-coordinator (Free Main Window: interview, UI sign-off, confirmation cards, read-only board, Autonomous policy & audit)
  └── Closed Contract Gate (t3-flow.py group submit + outbox[] + immutable groupScopeId)
        └── t3-branch-dispatcher (Pure Background State Machine: Single Writer for grouped t3-flow-v1 v2 & HOST batches)
              └── medium/large/high-risk task session (same threadId, same worktree, worktree-private t3-workflow-state.json)
                    ├── Stage 1: /t3-tri-plan       (triple-blind design + risk-based review + Phase 6 activation -> PLAN_COMMIT_SHA)
                    ├── Stage 2: /t3-tdd-adversarial (Steps 1–5.2) + Plan Calibration Gate (Step 5.2.5) -> IMPLEMENTED_SHA
                    ├── Stage 3: /t3-cr-loop + exact PR-diff & SHA pre-push gate (loads Plan + t3-workflow-state.json)
                    └── [on-demand / pre-settle] /t3-task-cleanup (publishes sidecar cleanup receipt -> single settle)
```

**Red/Blue TDD。** Blue 负责实现与单元测试，Red 负责独立的业务场景（包括需要保持不变的行为）。可从[项目测试清单](references/test-scope.md)中选择聚焦、任务级或发布级集合。对证据充分的普通完整 TDD 任务，统筹线程会[申请常规审查](references/policy.md)；已有审查和高风险审查保持严格模式。

**断点重试。** [`/t3-retry`](skills/t3-retry/SKILL.md) 冻结对话锚点与隐藏的 Git 树快照，批量 Fork 多个模型（改代码的重试使用隔离工作树），对比 Diff 并采纳胜者。开启本地统计时，已结算的对比会反馈给 `/t3-insights` 和 `/t3-model-settings`。重试只在你明确要求时进行。

<details>
<summary><strong>通信与证据</strong></summary>

新的本地三阶段任务使用[短命令和带类型的回执](references/communication.md)。统筹线程准备 Host 参数、绑定实际运行、只消费一份结果，并在再次派发前重新检查任务工作树。原生输出取决于唤醒是否正常。默认消息通道使用同一个本地校验器。小型直接任务保留轻量路径；已有的未绑定任务或远程任务沿用原交接方式。

在本目录运行 `python3 -B scripts/t3-flow.py --help`。在已绑定任务的工作树中，用该脚本的绝对路径执行 `project --role coordinator` 查看摘要，或执行 `evidence --markdown` 查看已登记的检查及其 SHA 对齐情况。标记交付完成前请查看原始测试输出，仅凭当前 SHA 不能证明测试通过。

Git 公共目录中保存一份私有的 `t3-flow-v1` 派发台账，按统筹线程和任务区分，包含工作区绑定和回执哈希。恢复期间请保留它。该辅助脚本不会向服务器发送任何内容。统计范围与清理方式见[可观测性](references/observability.md)，另见[架构决策](../../docs/agent-architecture.md)。

</details>

### 编码 Worker 的并发上限

本机所有仓库和项目组合计，默认最多同时运行 **3** 个编码 Worker。其余任务按顺序排队，有空位后自动开始。Stage 1 规划不占名额。你可以调整总上限，也可以给某个仓库单独设限：

```bash
python3 -B scripts/t3-policy.py wip --scope global
python3 -B scripts/t3-policy.py wip --scope global --set 5 --revision REVISION
python3 -B scripts/t3-policy.py wip --scope project --repo PATH --set 1 --revision REVISION
python3 -B scripts/t3-flow.py wip inspect
```

`0` 表示取消该上限。最后一条命令显示谁占用名额、谁在排队。

请了解以下限制：

- 直接调用宿主的启动、未声明的 `remote-legacy` 启动、原始 `non-shared-legacy` 启动、旧版插件，以及你自己直接发起的运行，既不会被拦截，也不计入名额。
- 两份登记文件都丢失，且你用 `wip repair --accept-lost-registry` 确认后，仍在运行的任务要到下一次受管步骤才重新计入，之前排队的任务也不会收到唤醒。不要删除 `~/.config/t3-workflow/wip/`，空目录会被当作首次使用。
- 有任务排队时，一个定时任务每 15 分钟检查一次队列，会消耗少量模型 token。脚本无法调用 T3，因此要由某个 Agent 创建它。没有任务排队后它会自行删除。

详见[并发上限说明](references/wip-cap.md)。

### 跨仓库的工作

一个仓库的需求同时需要改动另一个仓库时，让统筹线程来安排即可。它会读取对方仓库的项目组记录，查找那里仍在运行的统筹线程。只有一个匹配时，需求会直接交给它，并把链接发给你。有多个或一个都没有时，由你选择路线：

- **交给已有的统筹线程。** 它会收到目标、已锁定的决策和验收依据，并自行出示确认卡片。
- **新建统筹线程**，用于尚无统筹的分支或 stream。已被占用的分支和 stream 不会被接管。
- **直接派发。** 由当前项目组在对方仓库中执行任务，并把问题和结果转达给你。

对方仓库必须是本机上的 T3 项目，才能查到它的统筹线程。自主模式下，除非你主动要求，跨仓库路线仍会等你确认。详见[跨仓库说明](references/cross-repo.md)。

### 统筹线程之间的对等询问

两个功能常常会用到同一个端口、锁文件或模拟器。任务因此受阻时，统筹线程会找到占用资源的那个活跃统筹线程，并只问一个问题。想确认另一条分支上某个契约的现状这类只读事实，也可以这样问。

- **一问一答。** 问题不会转发，回答不会再被回复，等待有上限（默认 90 秒）。询问不携带任务，也不改动代码。
- **只有占用方能释放。** 四项检查全部通过后，它才会停止已登记的进程或删除已登记的锁文件：资源确实归它所有，任务及清理都已结束，没有人在使用，操作只涉及这一个对象。否则它会说明谁在使用以及原因。
- **决定权仍在你手里。** 启动任务的确认卡片会征求这项许可。没有明确结果时，由你选择换一个资源还是继续等待。模拟器和其他类型的资源不会自动释放。

它只适用于本机上的统筹线程。自主模式下，双方都会把询问记入审计。详见[对等询问说明](references/peer-inquiry.md)。

### 为长期运行的统筹线程换一个新线程

统筹线程主持的轮次多了，会变慢，也容易遗漏细节。满 20 轮后，它会用一行文字建议换新线程，之后每满 20 轮再提醒一次。可用 `group bootstrap --lead-refresh-threshold N` 修改这个数字。没有你的同意，什么都不会发生。

- **只需确认一次。** 你同意后，`group lead-rotate` 会启动一个新线程，接手分支、调度线程、进行中的任务、自主模式和正在关注的 PR。工作线程不会中断。
- **任何时刻只有一个主持线程。** 新线程接受之前，仍由旧线程主持。新线程如果没有启动，一切保持原样，也可以取消。
- **不会悄悄丢失内容。** 新线程会读取旧线程里后来收到的消息，执行其中的指令前先问你。只有旧线程空闲且全部内容都已移交，才会归档它。无法完成的步骤会告诉你。

详见[轮换说明](references/lead-rotation.md)。

### Kerrigan：一个线程对接所有统筹线程

同时运行多个统筹线程时，提问会分散在各个线程里。在任意线程中打开 `/t3-kerrigan`，就能在一处统一跟进。它是可选的，适用于本机所有仓库，同一时间只有一个。

- **集中查看。** 里程碑、阻塞、决策和访谈问题都会带着编号、所属仓库和链接出现。Kerrigan 原样展示统筹线程的文字，不附加意见。
- **两处都能回答。** 可以在 Kerrigan 里回复（“#12 选 2”），也可以在统筹线程里直接回答，那里始终保留全文。以先到的回答为准。如果问题中途有改动，会先重新展示，再采用你的回答。
- **可以从这里发起需求。** 说明需求并指出项目，它会转给负责的统筹线程；没有的话，经你确认分支后新建一个。
- **不依赖它也能工作。** 没有打开或关闭 Kerrigan 时，各统筹线程照常直接与你对话。未完成的事项保存在磁盘上，压缩上下文后也不会丢失。

合并 PR、正式发布等不可逆操作，需要你重新发一条写明编号的回答。界面稿、模型设置和密钥始终留在统筹线程里。自主模式下，只有 PR 创建与合并、任务完成、会话结束以及真正的外部阻塞会送到 Kerrigan。跨仓库移交和对等询问仍在统筹线程之间直接进行。详见 [Kerrigan 说明](references/kerrigan.md)。

### 重型构建与过期运行

安装测试门禁 hook 后，归档、导出和 Release 构建会像完整测试一样，推迟到最终门禁再执行；Debug 构建不受影响。项目中其他耗时的命令，可以在测试策略里用 `heavyBuildPatterns` 和 `releaseBuildPatterns` 补充。构建通过只记为构建，不会算作测试通过。

不再需要的受管运行会自动结束：有新提交后，下一次解锁或运行会替换旧的运行；工作线程暂停等你决定时，也会停掉自己的运行。门禁只会向已确认属于自己的进程发送信号，其他进程一律不动，并在提示中说明该怎么处理。详见[重型构建、自动结束、限制与升级顺序](references/test-scope.md#heavy-builds)。

请在没有受管运行时，为本机上的所有 Agent 同时更新 `t3-workflow` 和 `t3-cr-loop`。

### 构建产物与磁盘审计

任务的构建往往会留下数 GB 的文件。安装测试门禁 hook 后，`xcodebuild`、`swift build` 和构建脚本在命令行中写明的输出目录会自动登记到任务名下。缺少 `-derivedDataPath` 时只会提示一个可用目录，不会因此修改或拦截命令。由统筹管理的任务收尾时，清理回执会与这些目录和磁盘实际情况核对。如有遗漏，工作线程先更正回执，任务才能结算。

想知道本机还剩下什么，运行磁盘审计即可。它可以在任意目录运行，不删除任何内容，也不启动 Git 命令：

```bash
python3 -B plugins/t3-workflow/scripts/t3-flow.py disk-audit
```

它会列出已完成任务的工作树、已登记和来源不明的构建产物，并附上 DerivedData、模拟器等大目录供参考。脚本可加 `--json`。详见[构建产物说明](references/build-outputs.md)。

### 删除已完成任务的工作树与分支

默认情况下，任务完成后会保留它自己的工作树、本地分支和 `origin` 上的分支。你可以让清理流程删除其中任意几项，包括远程分支。以下三种情况会询问你：你亲自运行 `/t3-task-cleanup`、统筹线程结算任务，以及统筹线程退役。

- **可以只选这一次，也可以长期生效。** 选择要删除的目标，需要时勾选**记住本次选择，以后不再询问**。任务清理和统筹线程退役各有一份偏好，可用于所有项目或单个项目。在 `/t3-model-settings` 中修改，保存在 `~/.config/t3-workflow/strategy.json`。
- **退役仍然需要确认码。** 已保存的偏好只会跳过“删除哪些目标”这一问。你始终会看到完整的 Dry-Run，并用其中的确认码确认。
- **无法确定就保留。** 只要合并未得到证明、PR 仍未关闭、有未提交或新增的改动、分支受保护、仍有程序在使用该目录，或 `origin` 无法访问，三项都会保留。报告会逐项说明原因。
- **先列出被忽略的文件。** 计划会列出 `.env` 等被 Git 忽略的文件。如果某个文件在主检出目录中没有完全相同的副本，工作树就会保留，除非任务清理已将它作为本任务的遗留文件删除。
- **中断后可以继续。** 已完成的删除都有记录。让统筹线程用 `resume` 完成未结束的操作即可。

工作树删除后无法恢复。只要 Git 中还有对应的提交，就可以用报告里的提交重新创建分支。详见[清理目标说明](references/cleanup-targets.md)。

### Native UI Bridge

Native UI Bridge 是一个本机服务，为 T3 Code 0.1.17 及以上版本的内嵌 Yoyo 界面提供数据和操作，覆盖 Kerrigan 总台、项目组、自主模式审计、断点重试和模型设置。它本身没有界面。内嵌界面需要另外的自定义前端，本插件不包含。**没有连接前端时一切照旧**，继续使用本文介绍的面板和对话。

- **只在本机。** 只监听 `127.0.0.1`，只响应持有短期租约的前端，空闲 30 分钟后退出。它不会自行启动。
- **规则和记录不变。** 所有写入仍由原有模块完成。回答提问、发起需求和清理任务仍是一条消息，由你在线程里亲自提交。
- **中断后可恢复。** 重复的请求返回已记录的结果。采纳过程因崩溃中断时，会说明当前状态，并只给出仍然安全的选项。

运行 `python3 -B plugins/t3-workflow/scripts/t3-native-bridge.py capability` 可以查看是否已连接内嵌界面，以及未连接的原因。详见 [Bridge 契约](references/native-ui-bridge.md)。

### 视觉还原门禁

按已定稿设计实现的界面，成品必须与设计一致。启动任务时只要指定了设计稿，在独立评审对照设计检查过真实应用的截图之前，任务就不能完成、不能提 PR，也不能合并。

- **大窗口也要检查。** 计划会写明要截图的尺寸、状态和主题，以及设计稿没有覆盖的尺寸应遵守的规则。桌面端必须包含 1280x800 和 1800x1100。
- **结论只对当时的界面有效。** 之后改动了可能影响界面的文件，结论就会失效。只改文档或测试不受影响。
- **是否豁免由你决定。** 平台限制导致无法修复时，你会看到具体问题、前后两张截图和原因，再作决定。自主模式只能批准证据充分的局部小偏差，长期授权不能批准豁免。
- **其他任务不受影响。** 没有设计稿的任务一切照旧。已启用门禁的任务没有关闭开关。

命令和原因代码见[视觉还原门禁说明](references/visual-gate.md)。

### T3 侧边栏

统筹线程始终置顶。各仓库的调度线程和工作线程统一收进一个可折叠的共享分组 **Background · Dispatchers & Workers**。调度线程空闲时会自动收起（settle），工作线程在清理结果通过验证后归档。想整理已有线程时，让统筹线程整理侧边栏即可：它会先给出计划，没有工作流记录的线程一律不动。详见[侧边栏说明](references/sidebar.md)。

## 观测、持久状态与自主模式

### 工作流报告

在派发**之前**，于面板 Global 中开启本地统计，或在统筹线程和工作线程运行 `t3-flow.py` 的环境中设置 `T3_WORKFLOW_METRICS=1`。这样会在本机记录交接过程。直接任务可能不留记录，之前的运行也无法追溯。用同一个本地账号读取[工作流报告](references/insights.md)。

```text
/t3-insights project --repo /path/to/project --days 30
```

报告不会修改模型设置或工作流策略。也可以把已有报告交给 Agent 离线阅读。

<details>
<summary><strong>报告模式、贡献分析与 token 统计</strong></summary>

诊断没有最低样本量要求。若要查看实际 token 数，请[导入服务商用量](references/observability.md#optional-local-collection)；仅凭本地字节数无法确定 token 用量。

用 [`contributions`](references/contributions.md) 比较揭盲后的 Tri-Plan 胜出、部分采纳、共同发现的 CR 问题和经核实的遗漏。同一个统计开关同时覆盖独立运行和绑定运行（需安装同级插件）。

用 `quality` 查看[发现、返工、反馈和影子证据](references/observability.md#quality-events)。统筹线程不会主动询问交付结果，反馈默认保持未知。你在实际使用后或 `/t3-insights` 复盘时明确告知结果，才会用 [`delivery-feedback`](references/observability.md#delivery-feedback) 记录。把 `project` 换成 `optimize` 可排查重试与失败，换成 `models` 可按模型查看导入的用量，两者都需保留 `--repo`。给 `models` 加 `--role reviewer` 可聚焦审查者用量。只有需要纳入本机全部项目时才使用 `/t3-insights overview`。

旧版插件测试可能在本机统计中留下测试记录。[`cleanup-phantoms`](references/observability.md#phantom-projects) 可预览这些记录；只有加上 `--apply` 才会删除，且须先停止旧版本的会话。

</details>

### 持久状态

长时间运行的任务把状态保存在工作树之外的 `$(git rev-parse --git-dir)/t3-workflow-state.json`，由 `scripts/t3-workflow-state.sh` 管理。Stage 2、Stage 3 和 `/t3-task-cleanup` 在 `freshContext: true` 或 `/clear` 之后可无损恢复。

<details>
<summary><strong>状态字段与隔离</strong></summary>

文件包含 `taskMeta`、`mergeState`、`planCalibration`、`crState` 和 `ownership`（`allDelegates[]`、`replaySlots[]`、`simulators[]`、`buildOutputs[]`）。它按关联工作树隔离，对 `git status` 和 `t3-cr-state.sh tree-clean` 不可见。

```bash
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
```

</details>

### 自主 / 夜间模式

[自主模式](skills/t3-autonomous-mode/SKILL.md)**默认关闭**。开启后每小时巡检进度，即使风险较高也会自行决策，包括 UI 审批和审查例外。只有需要登录等外部阻塞才需人工介入。自动合并 PR 要求：目标分支在允许范围内、PR 可合并、GitHub Codex 审查无问题，且预期提交上的必需检查全部通过。

项目组空闲时（没有未完成的任务、决策、命令、投递或未合并 PR），每小时巡检会暂停。自主模式保持开启，有新工作时恢复巡检。

关闭自主模式会移除巡检，并生成一份中文审计报告，列出备选项、决策理由、风险及尚未解决的阻塞。会话状态默认保存在仓库之外的 `~/.config/t3-workflow/autonomous/`，由 `scripts/t3-autonomous-state.sh` 管理。

## 验证与测试

在仓库根目录运行 T3 Workflow 的测试套件。

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
node --test plugins/t3-workflow/model-settings/test_i18n.mjs
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
bash plugins/t3-workflow/scripts/test-t3-handoff.sh
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge*.py'  # 只测 Bridge
python3 -B -m unittest discover -s plugins/t3-workflow/observability
python3 -B -m unittest discover -s plugins/t3-workflow/retry
python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks
```

如需在不影响当前已安装技能的情况下测试安装，可给安装脚本传入指向临时目录的 `--target`，再对同一目标执行 `--check` 和 `--uninstall`。

## 相关插件

- [T3 Tri-Plan](../t3-tri-plan) —— Stage 1：独立方案、盲评、设计审查与 Trellis 激活。
- [T3 CR Loop](../t3-cr-loop) —— Stage 3：多轮审查，以及本地停止、本地合并和 PR 三种收尾流程。
- [Yoyo](../../README_CN.md) —— 套件总览与安装（[English](../../README.md)）。
- [ADR 001：Agent 架构](../../docs/agent-architecture.md)与 [ADR 002：执行策略](../../docs/execution-policy.md)。
