# T3 Workflow

Use `/t3-model-settings` to choose the model and reasoning effort for each role in T3 Code. The same settings carry into [T3 Tri-Plan](../t3-tri-plan) and [T3 CR Loop](../t3-cr-loop). [Install the suite](../../README.md#quick-start) or [install just this plugin](#installation).

## Local model settings

On a local T3 Code host, `/t3-model-settings` opens a new tab in the current thread’s **Browser**. Existing tabs stay in place. If agent browser access is disabled or the preview fails, the skill uses the system browser. You can also ask for the system browser or just a private link. Remote hosts use link-only mode. The link works on the host running the panel.

![English view of the model settings for a checkout redesign, with two task-specific overrides](../../docs/images/t3-model-settings-en.png)

The panel follows your browser’s preferred languages in order. The first English or Chinese entry wins. All Chinese variants use [Simplified Chinese](../../README_CN.md). Other languages fall back to English. Changing browser languages keeps your draft and preset preview intact. If your browser does not signal the change, save your edits before refreshing.

The panel lists the models and reasoning options available in T3 Code when you open it. Reopen it after changing providers to refresh the list. Choose a model and reasoning effort for each role, then select **Save changes**. The next batch picks up your choices, including later stages and review rounds on the same task. Active agents finish on their original models.

Use **Save as preset** to reuse a setup across projects. Preview a preset before applying it to the selected scope, or choose **Reset** on a role to inherit its settings again.

Requires Python 3.9+ (standard library). The launcher uses a random loopback port and a private browser link, and stops after 30 idle minutes. Preferences and presets live in `~/.config/t3-workflow/model-settings.json`. Project keys use the canonical Git common directory so linked worktrees share preferences. Thread and task keys additionally include the coordinator and unique task identifiers. Task settings require both a coordinator and task ID. A complete explicit ID pair supersedes an unrelated inherited workflow card and its pins. Conflicts with an explicitly supplied card or a partial ID pair stop dispatch. Clear the layer to remove them from local storage.

Per-role precedence is explicit invocation, task, thread, local project, native repository config, panel global, then native user config or built-in defaults. Plan and CR still require native onboarding and provider authorization. Their files are read-only inputs to the panel. The task card preserves scope IDs and explicit pins. Each new batch resolves the latest inherited choices before launch. Parallel slots and retries share an immutable selection receipt under `~/.config/t3-workflow/model-batches/`, keyed by project, thread, task and batch. Receipts record selected provider, model, effort and time. A retry of a recommended assignment rechecks the original route, version, subscription and authorization. If eligibility changes the retry pauses and keeps its original selection. They do not prove that the provider executed a request. The next idle stage transition can change the child thread’s host.

Old workflow state and `T3_MODEL_SNAPSHOT` are accepted as scope hints. Earlier versions did not distinguish pins from defaults. Carry over only explicitly confirmed selections with `--override` when resuming old tasks. Use the original panel task ID if known. T3 handoff consults the new-thread role only on start.

The [skill](skills/t3-model-settings/SKILL.md) calls T3’s browser tools. From a shell, plain `panel.py open` uses the system browser. The `--t3-preview` flag returns private JSON for `preview_open`, while `--no-browser` returns only the private link. Keep the full loopback URL intact.

Run `python3 -B -m unittest discover -s plugins/t3-workflow/model-settings` to verify settings and the native adapters. Run `node --test plugins/t3-workflow/model-settings/test_i18n.mjs` with Node.js 22.7+ to check browser language selection and translated labels. The panel itself does not require Node.js.

## Profiles and calibration

Best Performance ranks by peak measured acceptance for each role. Best Value minimizes cost per accepted result including retries. Both optimize supported effort by problem type. [Refresh with public evidence](references/model-calibration.md) before first use. Preview the version, eligibility, subscription and effort differences, then apply in the chosen scope or copy to Custom. Live catalogue listing alone does not establish subscription access. Coordinator and handoff remain advisory. Checks on open, following future active versions and local metrics are opt-in. An unavailable followed recommendation pauses new batches for that role. Restore the previous fixed choices in the panel or roll back the separate evidence version via the calibration CLI.

## Coordinating a branch

[Execution strategy](references/policy.md) inherits across the same four scopes, stored separately in `~/.config/t3-workflow/strategy.json`. Unconfigured tasks keep their route. Auto makes shadow comparisons only. Explicit [Standard](references/standard.md) uses one host context, a short plan, risk-based testing and an independent review checkpoint. Deep and Critical keep all three stages. Risk floors apply before launch.

For larger tasks the coordinator reuses one worktree and keeps the Host context unless the coordinator requests recovery or Host selection changes. Small, low-risk changes can go straight to implementation and verification.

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

Blue owns implementation and unit tests. Red owns independent business scenarios, including preserved behavior. Select a focused, task or release set from the [project inventory](references/test-scope.md). The coordinator [requests routine review](references/policy.md) on ordinary full TDD tasks with sufficient evidence. Existing and high-risk reviews remain strict.

## Communication and evidence

New local, three-stage tasks use [short commands and typed receipts](references/communication.md).
The coordinator prepares host arguments, binds the actual run, consumes a single result and
rechecks the task worktree before dispatching again. Native output is conditional on working
wakeups. The default message channel uses the same local validator. Small direct tasks retain
the lightweight path. Existing unbound or remote tasks retain the original handoff.

Run `python3 -B scripts/t3-flow.py --help` here. From a bound task's worktree, invoke that
absolute script path with `project --role coordinator` for a summary or `evidence --markdown`
for registered checks and their SHA alignment. Review the original test output before marking
delivery complete. A current SHA alone cannot prove a pass.

The Git common directory holds a private `t3-flow-v1` dispatch ledger keyed by coordinator and
task, including workspace bindings and receipt hashes. Retain it through recovery. No content
is posted to a server by this helper. For measurement scope and cleanup see
[observability](references/observability.md). See also the [architecture decision](../../docs/agent-architecture.md).

## Workflow insights

Enable local metrics under Global or set `T3_WORKFLOW_METRICS=1` wherever the coordinator and workers run `t3-flow.py` **before** dispatch. This records handoffs locally. Direct tasks may leave no records, and earlier runs cannot be recovered. Use the same local account to read the [workflow report](references/insights.md).

```text
/t3-insights project --repo /path/to/project --days 30
```

Diagnostics have no minimum sample size. To see actual token counts, [import provider usage](references/observability.md#optional-local-collection). Local byte counts alone cannot establish token usage.

Use [`contributions`](references/contributions.md) to compare revealed Tri-Plan wins, partial adoption, shared CR discoveries and verified omissions. The same metrics preference covers standalone and bound runs with sibling plugins installed.

Use `quality` to inspect [findings, rework, feedback and shadow evidence](references/observability.md#quality-events). Replace `project` with `optimize` to investigate retries and failures or `models` to inspect imported usage by model. Keep `--repo` for both. Add `--role reviewer` to `models` to focus on reviewer usage. Use `/t3-insights overview` only when you want all local projects included.

You can also give the agent an existing report to read offline. Reports leave model settings and workflow policies unchanged.

## Persistent State (`scripts/t3-workflow-state.sh`)

Long-running tasks persist `taskMeta`, `mergeState`, `planCalibration`, `crState`, and `ownership` (`allDelegates[]`, `replaySlots[]`, `simulators[]`, `buildOutputs[]`) outside the working tree at `$(git rev-parse --git-dir)/t3-workflow-state.json`. It is isolated per linked worktree, invisible to `git status` and `t3-cr-state.sh tree-clean`, and lets Stage 2, Stage 3, and `/t3-task-cleanup` resume losslessly after `freshContext: true` or `/clear`.

```bash
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
```

## Autonomous / Overnight Mode (`scripts/t3-autonomous-state.sh`)

[Autonomous mode](skills/t3-autonomous-mode/SKILL.md) is **off by default**. Once enabled, it checks progress hourly and makes decisions even at high risk, including UI approval and review exceptions. Only external blockers such as a required login need human intervention. Automatic PR merges require an allowed target, a mergeable PR, a clean GitHub Codex review and passing required checks on the expected commit.

Disabling the mode removes the patrol and produces a Chinese audit report with the alternatives, decision rationale, risks and any outstanding blockers. Session state lives outside the checkout under `~/.config/t3-workflow/autonomous/` by default.

## Included Skills

| Skill | Role |
| --- | --- |
| `t3-model-settings` | Local model, effort, preset and personal comparison calibration editor across the workflow. |
| [`t3-retry`](skills/t3-retry/SKILL.md) | Dual-dimensional breakpoints (context anchor + Git snapshot), isolated multi-model batch fork retries, adoption and comparison metrics. |
| [`t3-insights`](references/insights.md) | Reads local workflow measurements, UI/retry comparisons and suggests improvements. |
| `t3-handoff` | Sends a finalized design or plan to a coordinator, optionally starting a new thread. |
| `t3-branch-coordinator` | Free main window: bootstraps/binds Project Groups on any branch, clarifies scope, submits contract commands, and reports milestones/decisions. |
| `t3-branch-dispatcher` | Dedicated background state-machine dispatcher: Single Writer for grouped `t3-flow-v1` v2 records, HOST batches, silent stage advances, delivery verification and cleanup/settle. |
| `t3-tdd-adversarial` | Separates implementation and testing across worktrees and verifies each red-to-green result. |
| `t3-task-cleanup` | Checks ownership before removing task worktrees, temporary branches and build outputs at wrap-up. |
| `t3-autonomous-mode` | Makes decisions unattended and records the alternatives and risks for review. |

## Installation

Run these commands from the Yoyo checkout to link the nine skills into `~/.agents/skills/`.

```bash
bash plugins/t3-workflow/scripts/install-skills.sh
bash plugins/t3-workflow/scripts/install-skills.sh --check
```

Select **Restart agent session** in T3 Code. To install for a single project or another agent, add `--project /path/to/repo` or `--target "$HOME/.claude/skills"` to both commands. Use `--uninstall` with the same target to remove the links. To roll back a 15-role settings file to a 14-role legacy version cleanly, run `python3 -B plugins/t3-workflow/model-settings/panel.py downgrade-role DISPATCHER` (optionally pass `--capabilities "$CAPS_JSON"` to keep live-verified followed roles; without `--capabilities`, followed roles safely convert to custom while preserving saved models) after draining in-flight grouped tasks.
