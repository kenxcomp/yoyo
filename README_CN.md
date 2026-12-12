# Yoyo for T3 Code

**在 T3 Code 里，为设计、开发、测试和代码审查分别选模型。** Yoyo 的本地 Web UI 就在对话旁边。设好常用组合后，还可以只为某次任务调整个别角色，保留项目默认设置。

[English](README.md) · [快速开始](#快速开始) · [按场景选技能](#按场景选技能) · [模型设置详解](plugins/t3-workflow/README.md#local-model-settings)

![T3 Workflow 本地模型设置面板，展示本次任务的模型、推理强度和继承来源](docs/images/t3-model-settings.png)

*面板会按浏览器的语言偏好顺序，选择排在最前的中文或英文。中文统一显示简体，两者都没有时显示英文。[查看英文版](README.md)。*

## 快速开始

需要 T3 Code 和至少一个能运行子任务的模型服务商，以及 Git、Bash、Perl 和 Python 3.9+。面板只用 Python 标准库。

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

安装脚本会在 `~/.agents/skills/` 下为 10 个技能创建符号链接，请保留克隆的仓库目录。在 T3 Code 里选择 **Restart agent session**，然后在自己的项目里试试这条指令。

> 用 `/t3-model-settings` 打开当前项目的模型设置。

面板默认在当前线程的 **Browser** 中打开新标签页。内置浏览器不可用时，技能会改用系统浏览器打开同一个本地面板。你也可以直接指定用系统浏览器打开。

### 只为这次任务换模型

假设你要改版结账页，想让两个模型各出一份设计稿。下面按图中的示例调整任务主持和设计师 B 的设置。

1. 在这项任务中打开面板，在「生效范围」里选择 **本次任务**。
2. 在 **统筹与交接** 里给 **任务主持** 选模型，再到 **界面设计** 调整 **设计师 B** 的推理强度。**设计师 A** 继续沿用全局默认值。
3. 点击 **保存更改**。设置从下一批新派发的 Agent 开始生效。运行中的 Agent 和当前批次的重试继续用原配置。

### 复用常用配置

- **14 个角色**。从统筹、界面设计、方案评审到开发、测试和代码审查，每个角色都能单独选择模型和推理强度。
- **4 种范围**。先设全局默认值，再按项目、统筹线程或单次任务覆盖个别角色。同一项目的工作树共享项目配置。派发时明确指定的模型优先。
- **命名预设**。把整套配置存为「日常开发」或「发布前审查」，在其他项目里预览后再应用。单个角色也能随时恢复继承。

面板只监听本机回环地址，空闲 30 分钟后自动关闭。偏好和预设保存在本机，模型请求仍会发给你在 T3 Code 中授权的服务商。更换服务商后，重新打开面板即可刷新模型列表。

## 按场景选技能

[Yoyo 插件市场](.agents/plugins/marketplace.json)收录了 [T3 Workflow](plugins/t3-workflow)、[T3 Tri-Plan](plugins/t3-tri-plan) 和 [T3 CR Loop](plugins/t3-cr-loop)。可以单独用一个技能，也可以交给统筹线程串起各个阶段。

| 想做什么 | 从这里开始 | 工作方式 |
| --- | --- | --- |
| 写代码前先比较方案 | [`/t3-tri-plan`](plugins/t3-tri-plan) | 三个不同模型独立提案，裁判在不知道作者的情况下评选，定稿后再揭晓来源。需要已初始化 `.trellis/` 的项目。 |
| 统筹一个功能的交付 | [`/t3-branch-coordinator`](plugins/t3-workflow) | 明确目标分支和验收条件。较大的任务在同一工作树中依次完成规划、开发和审查。 |
| 让测试独立于实现 | [`/t3-tdd-adversarial`](plugins/t3-workflow/skills/t3-tdd-adversarial/SKILL.md) | Blue 写实现，Red 在独立工作树中写测试，验证测试能在修复前失败、修复后通过。 |
| 审查分支并修复问题 | [`/t3-cr-loop`](plugins/t3-cr-loop) | 首轮由多个模型联合审查，后续由单个模型复查改动并做最终确认。默认在本地结束。 |

第一次体验可以在有提交的功能分支上运行 `/t3-cr-loop`。规划和代码审查在首次运行时会分别引导你配置模型并授权服务商。要在本地合并，使用 `/t3-cr-loop-merge`。要推送并创建或更新 PR，使用 `/t3-cr-loop-pr`。

[**T3 Workflow**](plugins/t3-workflow) 还提供三个技能。用 `/t3-handoff` 交接已确认的设计，用 `/t3-task-cleanup` 清理任务创建的资源，用 `/t3-autonomous-mode` 开启无人值守。自主模式默认关闭，开启后可以自动处理高风险决策，并将满足条件的 PR 合并到允许的目标分支。

## 旧版插件

原有的 8 个独立 Claude Code 和 Codex 插件已停止在本仓库维护。仍在使用旧插件的用户可以从[清理前的固定版本](https://github.com/kenxcomp/yoyo/tree/da52020af28471f368d3dfd75b444f838676404f)获取源码、安装说明和市场清单。

<details>
<summary>单独下载旧版插件市场</summary>

```bash
git clone https://github.com/kenxcomp/yoyo.git yoyo-legacy &&
  git -C yoyo-legacy switch --detach da52020af28471f368d3dfd75b444f838676404f
```

</details>

**许可证** · MIT
