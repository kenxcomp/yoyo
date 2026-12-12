# Yoyo for T3 Code

**Choose a model for each role in a local web UI.** Have one model write code, another write tests and a team of models review the result. Change the lineup for a single task without touching your project defaults.

[简体中文](README_CN.md) · [Quick start](#quick-start) · [Workflow guide](#choose-a-workflow) · [Model settings](plugins/t3-workflow/README.md#local-model-settings)

![T3 Workflow model settings showing task-specific model and effort changes alongside inherited project defaults](docs/images/t3-model-settings.png)

*The panel in Chinese, with example data. The task host and Designer B have pending changes. The other two roles inherit their settings.*

## Quick start

You need T3 Code with a provider that can run child tasks, Git, Bash, Perl and Python 3.9+. The panel uses the Python standard library.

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

Keep the checkout in place. The installers link 10 skills into `~/.agents/skills/`. Select **Restart agent session** in T3 Code, then send this prompt in your project.

> Open `/t3-model-settings` for this project.

### Try a change for one task

Suppose you want a more thorough review of a checkout change, but your usual settings work well for everything else.

1. Open the panel from that task and choose **本次任务** (This task) → **代码审查** (Code review).
2. Pick the models for the first review under **代码联合审查**. Choose a single reviewer and reasoning effort for follow-ups under **常规审查**.
3. Click **保存更改** (Save changes). The next batch picks up the changes. Running agents and retries in the same batch keep their assignments.

### Reuse a setup

- **14 roles.** Set the model and reasoning effort separately for coordination, UI design, planning, implementation, testing and review.
- **Four scopes.** Set defaults for all projects, then override individual roles for a project and its worktrees, a coordinator thread or a single task. Explicit choices at dispatch take priority.
- **Named presets.** Save the full set of roles, preview it in another project and apply it when ready. Reset any role to inherit its settings again.

The panel listens on loopback and closes after 30 idle minutes. Preferences stay on your machine. Model calls still go to the providers you authorize in T3 Code. Reopen the panel after changing providers to refresh the model list.

## Choose a workflow

The [Yoyo marketplace](.agents/plugins/marketplace.json) includes [T3 Workflow](plugins/t3-workflow), [T3 Tri-Plan](plugins/t3-tri-plan) and [T3 CR Loop](plugins/t3-cr-loop). Start with one skill or have the coordinator run the stages together.

| Goal | Start with | What happens |
| --- | --- | --- |
| Compare designs before coding | [`/t3-tri-plan`](plugins/t3-tri-plan) | Three different models propose solutions independently. A judge evaluates anonymous proposals before seeing who wrote them. Requires a Trellis project with `.trellis/`. |
| Coordinate a feature | [`/t3-branch-coordinator`](plugins/t3-workflow) | Define the target branch and acceptance criteria. Larger tasks move through planning, implementation and review in the same worktree. |
| Test an implementation independently | [`/t3-tdd-adversarial`](plugins/t3-workflow/skills/t3-tdd-adversarial/SKILL.md) | Blue writes the implementation and Red writes tests in separate worktrees. Verify that the tests fail before the fix and pass afterwards. |
| Review a branch and fix findings | [`/t3-cr-loop`](plugins/t3-cr-loop) | Multiple models review the first diff. A single reviewer checks fixes and confirms the final result. The default command stops locally. |

For a first run, try `/t3-cr-loop` on a branch with committed changes. Planning and review each have a first-run setup for models and provider access. Use `/t3-cr-loop-merge` for a local merge or `/t3-cr-loop-pr` to push and open or update a pull request.

[**T3 Workflow**](plugins/t3-workflow) also includes `/t3-handoff` for approved designs, `/t3-task-cleanup` for task-owned resources and `/t3-autonomous-mode` for unattended work. Autonomous mode is off by default. When enabled, it can make high-risk decisions and merge eligible PRs into allowed branches.

## Earlier plugins

The eight standalone Claude Code and Codex plugins are no longer maintained here. Their source, installation guides and marketplace files remain in the [last snapshot before the T3-only cleanup](https://github.com/kenxcomp/yoyo/tree/da52020af28471f368d3dfd75b444f838676404f). Use that revision if you depend on an older plugin.

<details>
<summary>Get a separate copy of the old marketplace</summary>

```bash
git clone https://github.com/kenxcomp/yoyo.git yoyo-legacy &&
  git -C yoyo-legacy switch --detach da52020af28471f368d3dfd75b444f838676404f
```

</details>

**License** · MIT
