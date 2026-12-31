# Yoyo for T3 Code

**Multi-model engineering orchestration for T3 Code.** Yoyo takes a change from requirement to pull request and lets you choose a model for each role. In the full pipeline, planning, implementation, testing and review run as separate agents with explicit handoffs.

- **Models by role.** Set the model and reasoning effort for 15 roles in a local web UI next to your conversation, for one task, a coordinator, a project or all projects.
- **Plan, build, review.** Triple-blind planning, Red/Blue adversarial TDD and code review by a multi-model council.
- **Coordination.** You talk to one Branch Coordinator. Its background Dispatcher is the single writer of workflow state. The optional Kerrigan hub brings all your coordinators into one thread.
- **Unattended work.** Autonomous / overnight mode is opt-in, and a local panel lets you audit its decisions.
- **Checks and limits.** A visual fidelity gate runs before the PR when a task builds a locked design. A machine-wide cap limits coding Workers, 3 at a time by default.
- **Across repositories.** Route work into another repository, or ask the coordinator that holds a port or lockfile you need.
- **Retry and clean up.** Fork several models from a breakpoint, compare the results, and audit the disk space that finished tasks still use.

[简体中文](README_CN.md) · [First-time installation](#first-time-installation) · [Upgrade](#upgrade-an-existing-installation) · [Workflow guide](#choose-a-workflow) · [Model settings](plugins/t3-workflow/README.md#local-model-settings)

![Model settings for a checkout redesign. Task host and Designer B have unsaved changes. Handoff and Designer A inherit their settings.](docs/images/t3-model-settings-en.png)

*The panel follows your browser’s language preferences. It uses the first English or Chinese entry and defaults to English if neither is listed. [See the Chinese version](README_CN.md).*

## Quick start

### First-time installation

You need T3 Code with a provider that can run child tasks, Git, Bash, Perl and Python 3.9+. The panel and workflow scripts use the Python standard library.

Open a terminal in the directory where you want to keep Yoyo. Run the following commands to install and verify all three plugins.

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

Look for 15 `OK` lines, one per skill. The installers create symlinks in `~/.agents/skills/`, so keep the cloned directory in place. To enable process-level guardrails across Claude Code, Antigravity and Codex — both tiered `PreToolUse` test-gate hooks (blocking mid-task full suites, deduplicating same-HEAD runs, and diagnosing failures including `invocation-error` misconfigurations) and multi-harness `Stop` reporting hooks (catching unreported milestones, PR publications, and unacked wakes/outbox via HMAC task binding and single-turn circuit breakers while leaving normal work untouched) — install `t3-workflow` with `--with-hooks`, or manage each hook family independently with `--hooks-only --test-gate-hooks` / `--hooks-only --reporting-hooks` (adding `--check` or `--uninstall` never removes skill symlinks or third-party hooks; set `T3_FLOW_AUTO_DELIVER=0` to disable automatic `--deliver` wake delivery). Optionally add `.t3-test-policy.json` in a repo or `~/.config/t3-workflow/test-policy.json` for custom test runners. In T3 Code, select **Restart agent session**, then try this prompt in your project.

> Open `/t3-model-settings` for this project.

The panel opens in a new **Browser** tab in this thread. If T3 Code’s browser is unavailable, the skill opens the same local panel in your system browser. You can also ask for the system browser explicitly.

Save your model choices, then start a task with `/t3-branch-coordinator`. Follow any first-run prompts from Tri-Plan or CR Loop to authorize providers.

### Upgrade an existing installation

Finish active tasks on their original protocol or keep their original checkout available. For an installation made with the scripts above, run the following from a clean `main` branch in the original Yoyo clone. Existing links follow the updated files. Reinstalling adds any missing links.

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

If you also installed into `~/.claude/skills`, repeat both installer commands with `--target "$HOME/.claude/skills"`. For a project installation reuse the original `--project <repo>`. Then select **Restart agent session**.

`WRONG SOURCE` means a link still points elsewhere. To move installations, run the original checkout’s installer with `--uninstall` for the affected plugin and target, then install and check from the new checkout. The scripts preserve other links, regular directories and preferences and presets in `~/.config/t3-workflow/model-settings.json`. Project settings follow the target project's Git common directory. A fresh clone of that project creates a new scope.

### Change models for one task

For a checkout redesign, you want two independent UI proposals. The example above changes the task host and Designer B while keeping Designer A on the global default.

1. Open the panel from the task and select **This task** under **Scope**.
2. Under **Coordination**, choose a model for **Task host**. Under **UI design**, adjust **Designer B**’s reasoning effort. Leave **Designer A** unchanged.
3. Click **Save changes**. The next batch uses the new settings. Running agents and retries in the current batch keep their original assignments.

### Reuse a setup

- **15 roles.** Set the model and reasoning effort separately for coordination (`DISPATCHER`, `HOST`, `HANDOFF`), UI design, planning, implementation, testing and review.
- **Four scopes.** Set defaults for all projects, then override individual roles for a project and its worktrees, a project group / coordinator scope (`groupScopeId`) or a single task. Explicit choices at dispatch take priority.
- **Named presets.** Save the full set of roles, preview it in another project and apply it when ready. Reset any role to inherit its settings again.

The panel listens on loopback and closes after 30 idle minutes. Preferences stay on your machine. Model calls still go to the providers you authorize in T3 Code. Reopen the panel after changing providers to refresh the model list.

Read the [multi-agent architecture decision](docs/agent-architecture.md) for stage handoffs, recovery and blind review boundaries. Use [offline replay and optional local measurements](plugins/t3-workflow/references/observability.md) to check communication overhead.

### From installation to delivery

After installation you talk only to the coordinator's free main window. A paired background dispatcher launches each batch and advances the stages.

![Yoyo business flow after installation, shown as swimlanes for you, the free main window, the background dispatcher, execution agents and local data. You install Yoyo, set models and start a task. The main window sets up a project group, interviews you and confirms scope and tier, then submits a contract command. The dispatcher launches batches and orchestrates Plan, Implement and CR & PR, or the single-thread Direct/Standard lane. Decision gates come back to you or to autonomous mode. After the delivery check, the main window reports milestones, and you accept, merge, clean up and review.](docs/images/yoyo-business-flow-en.svg)

*Numbers show the usual order. Dashed amber lines show local data and the opt-in metrics.*

## Choose a workflow

The [Yoyo marketplace](.agents/plugins/marketplace.json) includes [T3 Workflow](plugins/t3-workflow), [T3 Tri-Plan](plugins/t3-tri-plan) and [T3 CR Loop](plugins/t3-cr-loop). Start with one skill or have the coordinator run the stages together.

![Yoyo workflow routing map. Model settings and handoff feed the branch coordinator (free main window), which submits closed contract commands to the dedicated background branch dispatcher. The dispatcher routes each task by execution tier to a single-thread lane or the three-stage pipeline of Tri-Plan, Red/Blue TDD and CR Loop, and returns structured decisions/milestones to the main window. Cleanup, autonomous mode and insights sit around the pipeline. You talk to the coordinator directly or, optionally, through the Kerrigan hub.](docs/images/yoyo-workflow-routing-en.svg)

*Solid lines show the coordinated route. Dotted lines show standalone starts and opt-in local observations. Amber diamonds mark decision gates that `/t3-autonomous-mode` can decide when enabled.*

| Goal | Start with | What happens |
| --- | --- | --- |
| Compare designs before coding | [`/t3-tri-plan`](plugins/t3-tri-plan) | Three different models propose solutions independently. A judge evaluates anonymous proposals before seeing who wrote them. Requires a Trellis project with `.trellis/`. |
| Coordinate a feature | [`/t3-branch-coordinator`](plugins/t3-workflow) | Free main window: bootstrap or bind a Project Group on any branch, clarify requirements and acceptance criteria, then submit closed contract commands to the paired background `t3-branch-dispatcher` which runs planning, implementation and review in the same worktree. |
| Follow several coordinators at once | [`/t3-kerrigan`](plugins/t3-workflow/skills/t3-kerrigan/SKILL.md) | Optional. One thread per machine shows the milestones and questions of all local coordinators, relays your answers and routes new requests, whatever repository they belong to. |
| Test an implementation independently | [`/t3-tdd-adversarial`](plugins/t3-workflow/skills/t3-tdd-adversarial/SKILL.md) | Blue implements and unit-tests. Red independently checks business behavior. Verify new or fixed behavior goes red to green and retained behavior stays green. |
| Review a branch and fix findings | [`/t3-cr-loop`](plugins/t3-cr-loop) | Multiple models independently review the full initial diff. Follow-up depends on impact and risk. The default command stops locally. |
| Retry from a breakpoint across models | [`/t3-retry`](plugins/t3-workflow/skills/t3-retry/SKILL.md) | Freeze a conversation anchor plus hidden Git tree snapshot, batch-fork multiple models (with isolated worktrees for code edits), adopt the winner and feed win-rate metrics back into `/t3-insights` and `/t3-model-settings`. |
| Find communication overhead | [`/t3-insights`](plugins/t3-workflow/references/insights.md) | Inspect local measurements, UI/retry comparison win rates and replacement flows without changing settings. |

For a first run, try `/t3-cr-loop` on a branch with committed changes. Planning and review each have a first-run setup for models and provider access. Use `/t3-cr-loop-merge` for a local merge or `/t3-cr-loop-pr` to push and open or update a pull request.

[**T3 Workflow**](plugins/t3-workflow) also includes `/t3-handoff` for approved designs, `/t3-task-cleanup` for task-owned resources, and if you select them also the task's own [worktree, local branch and remote branch](plugins/t3-workflow/README.md#deleting-a-finished-tasks-worktree-and-branches), a read-only [`disk-audit`](plugins/t3-workflow/README.md#build-outputs-and-disk-audit) of what finished tasks left on the disk, [`/t3-coordinator-cleanup`](plugins/t3-workflow/references/coordinator-cleanup.md) to retire a finished coordinator with everything it owns, and `/t3-autonomous-mode` for unattended work. A coordinator can also [route work into another repository](plugins/t3-workflow/references/cross-repo.md): to the coordinator that already runs there, to a new one, or as a task it dispatches itself. If another active coordinator on this machine holds a port or lockfile that blocks your task, it can send that coordinator one [peer inquiry](plugins/t3-workflow/references/peer-inquiry.md). The owner answers, and releases the resource only when it is proven stale. A task that builds a screen from a locked design passes a [visual fidelity gate](plugins/t3-workflow/references/visual-gate.md) before its PR: an independent Judge compares captures of the real app with the design. If you run several coordinators, the optional [`/t3-kerrigan`](plugins/t3-workflow/references/kerrigan.md) gives you one thread for all of them: it shows their milestones and questions, carries your answers back and sends a new request to the right coordinator. You can still talk to every coordinator directly. A local [Native UI Bridge](plugins/t3-workflow/references/native-ui-bridge.md) offers the same data and actions to an embedded view in T3 Code 0.1.17 or newer. That view needs a separate frontend, and without one nothing changes. Autonomous mode is off by default. When enabled, it can make high-risk decisions and merge eligible PRs into allowed branches. When it ends, a local audit panel shows every decision by category. You can confirm them, copy a correction prompt, or choose "Don't ask again" for a category in this project or in all projects. These [standing rules](plugins/t3-workflow/references/standing-rules.md) can be revoked at any time and never merge PRs, run destructive Git commands or publish releases.

New local three-stage tasks keep the Host context unless the coordinator needs a reset for capacity, handoff or recovery. For ordinary full TDD with assessed risk, coordinators can request [routine review](plugins/t3-workflow/references/policy.md). A locked three-way blind design can proceed to implementation planning. A clean initial council or eligible local recheck can proceed to final verification. Strict review remains for high-risk, existing and unspecified reviews. Ask the user whether to open separate cards for confirmed out-of-scope medium/high defects, grouping related instances by cause.

At most 3 coding Workers run at the same time on this machine by default, over all repositories, and further tasks wait in order. Change the [Worker cap](plugins/t3-workflow/README.md#a-cap-for-coding-workers) for the machine or one project with `t3-policy.py wip`.

[Select checks](plugins/t3-workflow/references/test-scope.md) for a patch, task acceptance or all modules' business integration scenarios before release. Keep project runner and authorization boundaries. [Tests follow the risk](plugins/t3-workflow/references/test-scope.md#tests-by-risk-class): core domain changes need full Red/Blue contract tests, while UI polish needs screenshots or interaction evidence and unit tests only where there is logic worth testing. In the `ui-light` review tier, findings about tests alone are [P3 and do not block](plugins/t3-cr-loop/README.md#risk-tiers). Compare UI options only for genuine design choices. Use breakpoint retries on request.

### Choose a workflow tier and model profile

Existing routes and role selections remain in place after upgrading. In `/t3-model-settings`, set the [execution tier](plugins/t3-workflow/references/policy.md) separately from the model profile. **Standard** keeps a short plan, implementation, tests and independent review in one task thread. **Auto** compares a suggestion with the existing route and leaves execution unchanged. Direct, Deep and Critical are available explicitly subject to risk and authorization.

- **Best Performance** ranks by role quality. **Best Value** compares cost per accepted result, including retries, subject to a quality threshold. Both select a cost-effective effort by problem type. Copy either to **Custom** to edit and save.
- An unavailable leader stays visible in grey. The panel highlights the best usable subscribed candidate. Confirm access locally when the provider omits entitlement information. Catalogue presence alone cannot establish coverage. Coordinator and handoff recommendations are advisory.
- To get started, ask the agent to “Use `/t3-model-settings` to research models and reasoning effort online and preview the results.” The host agent follows the [calibration procedure](plugins/t3-workflow/references/model-calibration.md). Gaps remain visible. Checks on open and following new versions are opt-in. Refresh evidence after seven days or a catalogue change. Activation requires authorization.

### Inspect a project’s workflow

Collection defaults to off. Before starting a task, enable local metrics under Global in the panel or set `T3_WORKFLOW_METRICS=1` wherever the coordinator and workers run `t3-flow.py`. This records handoffs locally. Direct tasks may leave no records, and earlier runs cannot be recovered. Diagnostics have no minimum sample size. Actual token counts require a [provider usage import](plugins/t3-workflow/references/observability.md#optional-local-collection).

Run [`/t3-insights contributions --repo /path/to/project --days 14`](plugins/t3-workflow/references/contributions.md) to inspect Tri-Plan wins and picks, shared or unique CR findings, and verified P0/P1 misses. The existing metrics switch covers standalone and bound runs when the plugins are installed together. Evidence for actual usage, adoption and later misses requires a verified follow-up. No automatic model changes.

Under the same local account, try `/t3-insights project --repo /path/to/project --days 30`. Replace `project` with `optimize` to investigate retries and failures or `models` to inspect imported usage by model. Use `quality` for unique discoveries, rework, feedback and shadow comparisons. The coordinator asks once after a delivery how it went. [No answer stays unknown](plugins/t3-workflow/references/observability.md#delivery-feedback). In a fresh Yoyo thread point `--repo` at the project where tasks actually ran. Check one delivery for coverage, look for patterns after 5–10 comparable tasks and consider a pilot after 20–30 per alternative. These [sample guidelines](plugins/t3-workflow/references/insights.md) provide no statistical guarantee. Use `/t3-insights overview` only when you want all projects included.

## Earlier plugins

The eight standalone Claude Code and Codex plugins are no longer maintained here. Their source, installation guides and marketplace files remain in the [last snapshot before the T3-only cleanup](https://github.com/kenxcomp/yoyo/tree/da52020af28471f368d3dfd75b444f838676404f). Use that revision if you depend on an older plugin.

<details>
<summary>Get a separate copy of the old marketplace</summary>

```bash
git clone https://github.com/kenxcomp/yoyo.git yoyo-legacy &&
  git -C yoyo-legacy switch --detach da52020af28471f368d3dfd75b444f838676404f
```

</details>

## Links

- [LINUX DO](https://linux.do/)

**License** · MIT
