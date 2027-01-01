# T3 Workflow

**Coordinate multi-model engineering in T3 Code, from requirement to pull request, with a model of your choice for each role.**

[![Version](https://img.shields.io/badge/version-1.11.0-c9ff5c?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)
[![Skills](https://img.shields.io/badge/skills-11-8f82ff?style=flat-square&labelColor=16171d)](#overview)
[![T3 Code](https://img.shields.io/badge/T3%20Code-plugin-ffd27a?style=flat-square&labelColor=16171d)](../../README.md)
[![Python](https://img.shields.io/badge/python-3.9%2B-a5a7b2?style=flat-square&labelColor=16171d)](#local-model-settings)
[![License](https://img.shields.io/badge/license-MIT-a5a7b2?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)

**English** · [简体中文](README_CN.md)

[Overview](#overview) · [Quick start](#quick-start--installation) · [Model settings](#local-model-settings) · [Coordination](#branch-coordination--execution-tiers) · [Observability](#observability-persistent-state--autonomous-mode) · [Verification](#verification--tests) · [Related plugins](#related-plugins)

![T3 Workflow routing map: control and intake, the optional Kerrigan hub, the Project Group control plane, execution and recovery lanes, and governance and observability](docs/images/t3-workflow-routing-en.svg)

<sub>Lime is the coordinated control path, indigo marks background and parallel work, amber marks observation, feedback and ◆ decision gates. The dispatcher alone writes grouped flow state, and the main window only submits closed contract commands.</sub>

Use `/t3-model-settings` to choose the model and reasoning effort for each role in T3 Code. The same settings carry into [T3 Tri-Plan](../t3-tri-plan) and [T3 CR Loop](../t3-cr-loop). [Install the suite](../../README.md#quick-start) or [install just this plugin](#quick-start--installation).

## Overview

T3 Workflow is the control and delivery layer of Yoyo.

- **Coordination.** Each Project Group pairs a Coordinator, which talks to you, with a background Dispatcher, the single writer of grouped flow state. The optional [Kerrigan hub](references/kerrigan.md) shows all local coordinators in one thread.
- **Delivery.** Model settings for 15 roles, design handoff, Red/Blue TDD, breakpoint retries and a [visual fidelity gate](references/visual-gate.md) before the PR of a task with a locked design.
- **Governance.** Opt-in [autonomous mode](#autonomous--overnight-mode) with an audit panel, and a [machine-wide cap for coding Workers](#a-cap-for-coding-workers), 3 by default.
- **Reach and upkeep.** [Cross-repository routing](references/cross-repo.md), [peer inquiry](references/peer-inquiry.md) between coordinators, task cleanup, a read-only [disk audit](#build-outputs-and-disk-audit), coordinator retirement and workflow reports.

| Skill | Role | When to use |
| --- | --- | --- |
| [`t3-model-settings`](skills/t3-model-settings/SKILL.md) | Local model, effort, preset and personal comparison calibration editor across the workflow. | Choose providers, models and reasoning effort by role for a task, thread, project or all projects. |
| [`t3-handoff`](skills/t3-handoff/SKILL.md) | Sends a finalized design or plan to a coordinator, optionally starting a new thread. | A UI design or spec was approved in another local agent and should become governed T3 work. |
| [`t3-branch-coordinator`](skills/t3-branch-coordinator/SKILL.md) | Free main window: bootstraps/binds Project Groups on any branch, clarifies scope, submits contract commands, and reports milestones/decisions. | Coordinate a feature or release branch from interview through delivery. |
| [`t3-branch-dispatcher`](skills/t3-branch-dispatcher/SKILL.md) | Dedicated background state-machine dispatcher: Single Writer for grouped `t3-flow-v1` v2 records, HOST batches, silent stage advances, delivery verification and cleanup/settle. | Paired 1:1 with a coordinator's Project Group. You do not start it by hand. |
| [`t3-tdd-adversarial`](skills/t3-tdd-adversarial/SKILL.md) | Separates implementation and testing across worktrees and verifies each red-to-green result. | An activated task needs implementation that is checked independently. |
| [`t3-retry`](skills/t3-retry/SKILL.md) | Dual-dimensional breakpoints (context anchor + Git snapshot), isolated multi-model batch fork retries, adoption and comparison metrics. | You are unhappy with a result and want to compare models from the same breakpoint. |
| [`t3-insights`](skills/t3-insights/SKILL.md) | Reads local workflow measurements, UI/retry comparisons and suggests improvements. See the [workflow report](references/insights.md). | Review communication overhead, retries, reviewer contributions and model usage. |
| [`t3-task-cleanup`](skills/t3-task-cleanup/SKILL.md) | Checks ownership before removing child worktrees, temporary branches and build outputs at wrap-up. Deletes the task's own [worktree and branches](#deleting-a-finished-tasks-worktree-and-branches) only if you select them. | A task is merged and green, and its resources should go. |
| [`t3-coordinator-cleanup`](skills/t3-coordinator-cleanup/SKILL.md) | Checks one Coordinator with all its Workers, Dispatchers, sessions and groups, shows every blocker or a Dry-Run, and retires them step by step after your confirmation. Can also delete the [worktrees and branches](#deleting-a-finished-tasks-worktree-and-branches) of its Workers. See the [contract](references/coordinator-cleanup.md). | A release or feature is finished and its whole Coordinator should go. |
| [`t3-kerrigan`](skills/t3-kerrigan/SKILL.md) | Optional shared front desk. One thread per machine shows what every local coordinator has to say, carries your answers back and routes new requests. See the [contract](references/kerrigan.md). | You run several coordinators and want to follow them in one place. |
| [`t3-autonomous-mode`](skills/t3-autonomous-mode/SKILL.md) | Makes decisions unattended and records the alternatives and risks. Opens a local audit panel to confirm decisions and manage revocable [standing rules](references/standing-rules.md). | You want overnight or unattended execution, or want to stop being asked about one kind of decision. It is off by default. |

## Quick start & installation

Run these commands from the Yoyo checkout to link the eleven skills into `~/.agents/skills/`.

```bash
bash plugins/t3-workflow/scripts/install-skills.sh
bash plugins/t3-workflow/scripts/install-skills.sh --check
```

Select **Restart agent session** in T3 Code, then try `/t3-model-settings` in your project.

| Need | Command or flag |
| --- | --- |
| Install for a single project | Add `--project /path/to/repo` to both commands. |
| Install for another agent | Add `--target "$HOME/.claude/skills"` to both commands. |
| Remove the links | Run `--uninstall` with the same target. |
| Add process-level guardrails | Add `--with-hooks` to install the `PreToolUse` test-gate hooks and the `Stop` reporting hooks. |
| Manage one hook family | `--hooks-only --test-gate-hooks` or `--hooks-only --reporting-hooks`, optionally with `--check` or `--uninstall`. |

The [suite getting-started guide](../../README.md#quick-start) describes what the hooks do, `T3_FLOW_AUTO_DELIVER=0` and custom test runners in `.t3-test-policy.json` or `~/.config/t3-workflow/test-policy.json`.

To roll back a 15-role settings file to a 14-role legacy version cleanly, run `python3 -B plugins/t3-workflow/model-settings/panel.py downgrade-role DISPATCHER` after draining in-flight grouped tasks. Optionally pass `--capabilities "$CAPS_JSON"` to keep live-verified followed roles. Without `--capabilities`, followed roles safely convert to custom while preserving saved models.

## Local model settings

On a local T3 Code host, `/t3-model-settings` opens a new tab in the current thread’s **Browser**. Existing tabs stay in place. If agent browser access is disabled or the preview fails, the skill uses the system browser. You can also ask for the system browser or just a private link. Remote hosts use link-only mode. The link works on the host running the panel.

![English view of the model settings for a checkout redesign, with two task-specific overrides](../../docs/images/t3-model-settings-en.png)

- **15 roles, 4 scopes & UI design mode.** Choose a model and reasoning effort for each role in one task, a coordinator thread, a project or all projects, then select **Save changes**. Under **UI design**, you can also choose how `/t3-branch-coordinator` handles unresolved visual design: **Dual-model comparison** (`UI_A`/`UI_B` in T3, default) or **External harness + `$t3-handoff`** (the coordinator outputs a ready-to-copy design prompt with optional saved extra instructions and pre-filled `$t3-handoff` return command, then pauses until finalized artifacts return with `UI_SIGN_OFF=completed`). The next batch picks up your choices, including later stages and review rounds on the same task. Active agents finish on their original models.
- **Live catalogue.** The panel lists the models and reasoning options available in T3 Code when you open it. Reopen it after changing providers to refresh the list.
- **Presets.** Use **Save as preset** to reuse a setup across projects. Preview a preset before applying it to the selected scope, or choose **Reset** on a role to inherit its settings again.
- **Languages.** The panel follows your browser’s preferred languages in order. The first English or Chinese entry wins. All Chinese variants use [Simplified Chinese](../../README_CN.md). Other languages fall back to English. Changing browser languages keeps your draft and preset preview intact. If your browser does not signal the change, save your edits before refreshing.
- **Local and private.** Requires Python 3.9+ (standard library). The launcher uses a random loopback port and a private browser link, and stops after 30 idle minutes. Preferences and presets live in `~/.config/t3-workflow/model-settings.json`.

<details>
<summary><strong>Scope keys, precedence and selection receipts</strong></summary>

Project keys use the canonical Git common directory so linked worktrees share preferences. Thread and task keys additionally include the coordinator and unique task identifiers. Task settings require both a coordinator and task ID. A complete explicit ID pair supersedes an unrelated inherited workflow card and its pins. Conflicts with an explicitly supplied card or a partial ID pair stop dispatch. Clear the layer to remove them from local storage.

Per-role precedence is explicit invocation, task, thread, local project, native repository config, panel global, then native user config or built-in defaults. Plan and CR still require native onboarding and provider authorization. Their files are read-only inputs to the panel.

The task card preserves scope IDs and explicit pins. Each new batch resolves the latest inherited choices before launch. Parallel slots and retries share an immutable selection receipt under `~/.config/t3-workflow/model-batches/`, keyed by project, thread, task and batch. Receipts record selected provider, model, effort and time. A retry of a recommended assignment rechecks the original route, version, subscription and authorization. If eligibility changes the retry pauses and keeps its original selection. They do not prove that the provider executed a request. The next idle stage transition can change the child thread’s host.

</details>

<details>
<summary><strong>Legacy state, shell usage and panel tests</strong></summary>

Old workflow state and `T3_MODEL_SNAPSHOT` are accepted as scope hints. Earlier versions did not distinguish pins from defaults. Carry over only explicitly confirmed selections with `--override` when resuming old tasks. Use the original panel task ID if known. T3 handoff consults the new-thread role only on start.

The [skill](skills/t3-model-settings/SKILL.md) calls T3’s browser tools. From a shell, plain `panel.py open` uses the system browser. The `--t3-preview` flag returns private JSON with an `environment-port` target for `preview_open`, while `--no-browser` returns only the private link. Keep the full loopback URL intact.

Run `python3 -B -m unittest discover -s plugins/t3-workflow/model-settings` to verify settings and the native adapters. Run `node --test plugins/t3-workflow/model-settings/test_i18n.mjs` with Node.js 22.7+ to check browser language selection and translated labels. The panel itself does not require Node.js.

</details>

### Profiles and calibration

Best Performance ranks by peak measured acceptance for each role. Best Value minimizes cost per accepted result including retries. Both optimize supported effort by problem type. [Refresh with public evidence](references/model-calibration.md) before first use. Preview the version, eligibility, subscription and effort differences, then apply in the chosen scope or copy to Custom.

- **First-time web consent, direct cache write & silent refresh.** Before the first online search (`webConsent: "unasked"`), the agent asks for your authorization once. After you grant it, subsequent manual or on-open checks run silently, write validated evidence directly into the local recommendation cache (leaving `Custom` and fixed choices untouched—applying recommendations is always your choice), and can be revoked anytime.
- **Post-refresh notification (`notifyOnRefresh`, default on).** After every online search (including silent refreshes), the agent notifies you with a concise summary of the latest findings, deltas and cited public references; toggling it off suppresses proactive notifications on background on-open checks while keeping explicit manual refresh reports.
- **Custom preferred & excluded references.** Configure your own trusted leaderboards or benchmarks (by public HTTPS URL or name, e.g. `https://arena.ai/leaderboard`, `https://agentduel.com/leaderboard`, or a named community benchmark) and exclude benchmarks you consider unrepresentative — either in the panel UI or via `python3 -B plugins/t3-workflow/model-settings/panel.py research {show|set-consent|set-notify|add-ref|remove-ref|exclude-ref|unexclude-ref|set}`.
- **Provider-level auto-detection with manual fallback.** Enabled T3 Code providers (`orchestrator_capabilities`) are auto-detected as available out of the box; you can exclude pay-as-you-go providers or manually confirm providers with unknown status per provider in the panel.

Live catalogue listing alone does not establish subscription access. Coordinator and handoff remain advisory. Checks on open, following future active versions and local metrics are opt-in. An unavailable followed recommendation pauses new batches for that role. Restore the previous fixed choices in the panel or roll back the separate evidence version via the calibration CLI.

## Branch coordination & execution tiers

`/t3-branch-coordinator` is the **Free Main Window**. It inspects the codebase first, runs an adaptive [design-tree requirement interview](references/requirement-interview.md) for vague, high-risk, or multi-branch work (skipping or lightening only clear, low-risk single-point fixes and gap-checking `$t3-handoff` payloads), runs UI sign-off and confirmation cards, keeps a read-only board and owns Autonomous policy and audit. It never writes flow state. Instead it submits closed contract commands to the paired background **`t3-branch-dispatcher`**, which is the single writer for grouped `t3-flow-v1` v2 records and HOST batches and advances authorized stages silently.

[Execution strategy](references/policy.md) inherits across the same four scopes, stored separately in `~/.config/t3-workflow/strategy.json`. Risk floors apply before launch.

| Tier | What runs |
| --- | --- |
| **Direct** | Small, low-risk changes go straight to implementation and verification. |
| **[Standard](references/standard.md)** | One host context, a short plan, risk-based testing and an independent review checkpoint. |
| **Deep** / **Critical** | All three stages: Tri-Plan, Red/Blue TDD and CR Loop. |
| **Auto** | Shadow comparisons only. Unconfigured tasks keep their route. |

For larger tasks the coordinator reuses one worktree and keeps the Host context unless the coordinator requests recovery or Host selection changes.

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

**Red/Blue TDD.** Blue owns implementation and unit tests. Red owns independent business scenarios, including preserved behavior. Select a focused, task or release set from the [project inventory](references/test-scope.md). The coordinator [requests routine review](references/policy.md) on ordinary full TDD tasks with sufficient evidence. Existing and high-risk reviews remain strict.

**Breakpoint retry.** [`/t3-retry`](skills/t3-retry/SKILL.md) freezes a conversation anchor plus a hidden Git tree snapshot, batch-forks several models (code-editing retries get isolated worktrees), compares diffs and adopts the winner. With local metrics enabled, resolved comparisons feed `/t3-insights` and `/t3-model-settings`. Retries run only at your request.

<details>
<summary><strong>Communication and evidence</strong></summary>

New local, three-stage tasks use [short commands and typed receipts](references/communication.md). The coordinator prepares host arguments, binds the actual run, consumes a single result and rechecks the task worktree before dispatching again. Native output is conditional on working wakeups. The default message channel uses the same local validator. Small direct tasks retain the lightweight path. Existing unbound or remote tasks retain the original handoff.

Run `python3 -B scripts/t3-flow.py --help` here. From a bound task's worktree, invoke that absolute script path with `project --role coordinator` for a summary or `evidence --markdown` for registered checks and their SHA alignment. Review the original test output before marking delivery complete. A current SHA alone cannot prove a pass.

The Git common directory holds a private `t3-flow-v1` dispatch ledger keyed by coordinator and task, including workspace bindings and receipt hashes. Retain it through recovery. No content is posted to a server by this helper. For measurement scope and cleanup see [observability](references/observability.md). See also the [architecture decision](../../docs/agent-architecture.md).

</details>

### A cap for coding Workers

By default at most **3** coding Workers run at the same time on this machine, over all repositories and groups. Further tasks wait in order and start when a slot is free. Planning in Stage 1 needs no slot. Raise or lower the cap, or give one repository its own:

```bash
python3 -B scripts/t3-policy.py wip --scope global
python3 -B scripts/t3-policy.py wip --scope global --set 5 --revision REVISION
python3 -B scripts/t3-policy.py wip --scope project --repo PATH --set 1 --revision REVISION
python3 -B scripts/t3-flow.py wip inspect
```

`0` removes a ceiling. The last command shows who holds a slot and who waits.

Know the limits:

- A raw host launch, an undeclared `remote-legacy` or raw `non-shared-legacy` launch, an older plugin version and a run that you start yourself are neither stopped nor counted.
- If both registry files are lost and you accept that with `wip repair --accept-lost-registry`, live runs are not counted until their next managed step, and tasks that waited before get no wake. Never delete `~/.config/t3-workflow/wip/`, because an empty folder looks like first use.
- While work waits, a schedule checks the queue every 15 minutes and uses some model tokens. An agent has to create it, because no script can call T3. It removes itself when nothing waits.

See the [cap reference](references/wip-cap.md).

### Work that spans repositories

When a requirement in one repository also needs changes in another, ask the coordinator to route it. It reads the Project Group records of the other repository and looks for coordinators that are live there. If exactly one matches, the requirement goes straight to it and you get its link. With several or none, you choose the route:

- **Hand off to an existing coordinator.** It receives the goal, locked decisions and acceptance evidence, and runs its own confirmation card.
- **Start a new coordinator** for a branch or stream that has none. An occupied branch and stream is never taken over.
- **Dispatch directly.** Your current group runs the task in the other repository and relays its questions and results to you.

The other repository must be a T3 project on this machine for its coordinators to be found. In autonomous mode a cross-repo route still waits for you unless you asked for it. See the [cross-repo reference](references/cross-repo.md).

### Peer inquiry between coordinators

Two features often need the same port, lockfile or simulator. When one blocks a task, the coordinator finds the active coordinator that owns it and sends one question. The same works for a single read-only fact, such as the state of a contract on the other branch.

- **One question, one answer.** Nobody forwards a question or answers an answer, and the wait is limited (90 seconds by default). An inquiry carries no task and changes no code.
- **Only the owner releases.** It stops the registered process or removes the registered lockfile only after four checks: the resource is its own, the task and its cleanup are finished, nobody uses it, and the action touches only this one object. Otherwise it says who uses it and why.
- **You stay in control.** The launch card asks for this permission. Without a clear result you choose between another resource and waiting. Simulators and other kinds are never released automatically.

It works between coordinators on this machine. In autonomous mode both sides record the inquiry in the audit. See the [peer inquiry reference](references/peer-inquiry.md).

### A fresh thread for a long-running coordinator

A coordinator thread that has led for many turns gets slow and forgets details. After 20 turns it adds one line that suggests a fresh thread, and again after each further 20. Change the number with `group bootstrap --lead-refresh-threshold N`. Nothing happens without your yes.

- **One confirmation.** After your yes, `group lead-rotate` starts a new thread that takes over the branch, the Dispatcher, running tasks, autonomous mode and watched PRs. Workers go on without a break.
- **One lead at every moment.** The old thread leads until the new one has accepted. If the new thread never starts, nothing has changed, and you can cancel.
- **Nothing is dropped silently.** The new thread reads what arrived in the old one and asks you before it follows an instruction from there. It archives the old thread only when that thread is idle and everything has moved. A step that cannot be done is shown to you.

See the [rotation reference](references/lead-rotation.md).

### Kerrigan: one thread for all coordinators

With several coordinators running, their questions are spread over several threads. Open `/t3-kerrigan` in any thread to get one place for all of them. It is optional, works for every repository on this machine, and there is only one at a time.

- **You see everything in one place.** Milestones, blockers, decisions and interview questions arrive with a number, the repository and a link. Kerrigan shows the coordinator's text unchanged and adds no opinion.
- **You answer in either place.** Reply in Kerrigan ("#12: option 2") or in the coordinator's own thread, which always has the full text too. The first answer counts, and a question that changed meanwhile is shown again before your answer is used.
- **You can start work there.** Describe a request and name the project. It goes to the coordinator that is responsible, or a new one starts after you confirm the branch.
- **Nothing depends on it.** Without Kerrigan, or after you close it, every coordinator talks to you directly. Open items are kept on disk and survive a compaction.

PR merges, releases and other irreversible steps need a fresh answer that names the number. Mockups, model settings and secrets stay in the coordinator thread. In autonomous mode only opened and merged PRs, finished tasks, the end of the session and real external blockers reach Kerrigan. Handoffs and peer inquiries still go directly from coordinator to coordinator. See the [Kerrigan reference](references/kerrigan.md).

### Heavy builds and outdated runs

With the test-gate hook installed, archives, exports and Release builds wait for the final gate, like a full test suite. Debug builds stay free. Add your own expensive commands with `heavyBuildPatterns` and `releaseBuildPatterns` in the test policy. A build that passes is recorded as a build and never counts as a test.

A managed run that nobody needs any more ends by itself: after a new commit, the next unlock or run replaces it, and a Worker that pauses for your decision stops its own run. The gate signals only processes that are proven to be its own. Everything else stays untouched, and the message says what to do. See [heavy builds, automatic ends, limits and the upgrade order](references/test-scope.md#heavy-builds).

Update `t3-workflow` and `t3-cr-loop` together, for every agent on the machine, while no managed run is active.

### Build outputs and disk audit

Builds of a task leave gigabytes behind. With the test-gate hook installed, folders that `xcodebuild`, `swift build` and build scripts name on the command line are registered for the task. A missing `-derivedDataPath` gives a hint with a folder to use, and no command is ever changed or blocked for it. When a coordinated task is wrapped up, its receipt is compared with these folders and the disk. If something is missing, the Worker corrects its report before the task is settled.

To see what is left over on this machine, run the audit. It works in any folder, deletes nothing and starts no Git command:

```bash
python3 -B plugins/t3-workflow/scripts/t3-flow.py disk-audit
```

It lists worktrees of finished tasks, registered and unexplained build outputs and, for information, large folders such as DerivedData and simulators. Add `--json` for scripts. See the [build output reference](references/build-outputs.md).

### Deleting a finished task's worktree and branches

By default a finished task keeps its own worktree, its local branch and its branch on `origin`. You can have the cleanup delete any of the three. It asks you when you run `/t3-task-cleanup` yourself, when a coordinator settles a task, and when you retire a coordinator.

- **You choose, once or for good.** Select the targets, and optionally **Remember this selection and do not ask again**. Task cleanup and coordinator retirement have separate preferences, for all projects or for one. Change them in `/t3-model-settings`. They live in `~/.config/t3-workflow/strategy.json`.
- **A retirement still needs your code.** A saved preference only skips the question about the targets. You always see the complete Dry-Run and confirm it with its code.
- **Unclear means kept.** Work that is not proven merged, an open PR, uncommitted or new changes, a protected branch, a program that still uses the folder or an unreachable `origin` keeps all three. The report names the reason for each target.
- **Ignored files are shown first.** The plan lists files that Git ignores, such as `.env`. A file without an identical copy in the main checkout keeps the worktree, unless the task cleanup removed it as a leftover of this task.
- **Interruptions are safe.** Finished deletions are recorded. Ask the coordinator to finish an open operation with `resume`.

A deleted worktree cannot be restored. A branch can be created again from the reported commit while Git still has it. See the [cleanup targets reference](references/cleanup-targets.md).

### Native UI Bridge

The bridge is a local service with the data and actions behind an embedded Yoyo view in T3 Code 0.1.17 or newer: the Kerrigan hub, project groups, the autonomous audit, breakpoint retry and model settings. It has no user interface of its own. The embedded view needs a separate custom frontend, which this plugin does not include. **Without a connected frontend nothing changes**, and the panels and chats described here stay in use.

- **Local only.** It listens on `127.0.0.1`, answers only a frontend that holds a short lease, and ends after 30 idle minutes. Nothing starts it on its own.
- **Same rules, same records.** Every write goes through the existing owners. Answers, new requests and task cleanup stay messages that you submit in the thread yourself.
- **Safe to interrupt.** A repeated request returns the recorded result. An adoption that a crash has cut off is shown with the choices that are still safe.

`python3 -B plugins/t3-workflow/scripts/t3-native-bridge.py capability` says whether an embedded view is connected and, if not, why. See the [bridge contract](references/native-ui-bridge.md).

### Visual fidelity gate

A task that builds a screen from a locked design has to look like it. When the launch names a mockup, the task cannot finish, open a PR or merge until an independent Judge has compared captures of the real app with the design.

- **Large windows count.** The plan names the sizes, states and themes to capture, and the rules for sizes that the design does not show. Desktop needs 1280x800 and 1800x1100.
- **A verdict fits one state of the UI.** A later change to a file that can affect the screen makes it stale. Changes to docs or tests do not.
- **Waivers are yours.** If a platform limit makes a fix impossible, you see the finding, both images and the cause, and decide. Autonomous mode can approve only small, localized deviations with proven evidence. Standing rules never can.
- **Other tasks are unaffected.** Without a mockup nothing changes, and there is no switch that turns the gate off for a gated task.

See the [visual gate reference](references/visual-gate.md) for commands and reason codes.

### T3 sidebar

Coordinators stay pinned at top level. Their Dispatchers and Workers go into one shared, collapsible group named **Background · Dispatchers & Workers**, across all repositories. An idle Dispatcher settles itself, and a Worker is archived after its cleanup is verified. To sort existing threads, ask the coordinator to tidy the sidebar. It shows a plan first and leaves threads without a workflow record alone. See the [sidebar reference](references/sidebar.md).

## Observability, persistent state & autonomous mode

### Workflow insights

Enable local metrics under Global or set `T3_WORKFLOW_METRICS=1` wherever the coordinator and workers run `t3-flow.py` **before** dispatch. This records handoffs locally. Direct tasks may leave no records, and earlier runs cannot be recovered. Use the same local account to read the [workflow report](references/insights.md).

```text
/t3-insights project --repo /path/to/project --days 30
```

Reports leave model settings and workflow policies unchanged. You can also give the agent an existing report to read offline.

<details>
<summary><strong>Report modes, contributions and token counts</strong></summary>

Diagnostics have no minimum sample size. To see actual token counts, [import provider usage](references/observability.md#optional-local-collection). Local byte counts alone cannot establish token usage.

Use [`contributions`](references/contributions.md) to compare revealed Tri-Plan wins, partial adoption, shared CR discoveries and verified omissions. The same metrics preference covers standalone and bound runs with sibling plugins installed.

Use `quality` to inspect [findings, rework, feedback and shadow evidence](references/observability.md#quality-events). The coordinator does not ask how a delivery went, so feedback stays unknown by default. When you report an outcome after real-world use or during a `/t3-insights` review, [`delivery-feedback`](references/observability.md#delivery-feedback) records it. Replace `project` with `optimize` to investigate retries and failures or `models` to inspect imported usage by model. Keep `--repo` for both. Add `--role reviewer` to `models` to focus on reviewer usage. Use `/t3-insights overview` only when you want all local projects included.

Earlier versions of the plugin tests could leave test records in your local store. [`cleanup-phantoms`](references/observability.md#phantom-projects) previews them. It deletes only with `--apply`, and only after you have stopped older sessions.

</details>

### Persistent state

Long-running tasks persist their state outside the working tree at `$(git rev-parse --git-dir)/t3-workflow-state.json`, managed by `scripts/t3-workflow-state.sh`. Stage 2, Stage 3 and `/t3-task-cleanup` resume losslessly after `freshContext: true` or `/clear`.

<details>
<summary><strong>State fields and isolation</strong></summary>

The file holds `taskMeta`, `mergeState`, `planCalibration`, `crState` and `ownership` (`allDelegates[]`, `replaySlots[]`, `simulators[]`, `buildOutputs[]`). It is isolated per linked worktree and invisible to `git status` and `t3-cr-state.sh tree-clean`.

```bash
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
```

</details>

### Autonomous / overnight mode

[Autonomous mode](skills/t3-autonomous-mode/SKILL.md) is **off by default**. Once enabled, it checks progress hourly and makes decisions even at high risk, including UI approval and review exceptions. Only external blockers such as a required login need human intervention. Automatic PR merges require an allowed target, a mergeable PR, a clean GitHub Codex review and passing required checks on the expected commit.

For a project group the hourly patrol pauses while the group is idle: no open task, decision, command, delivery or pull request. The mode stays on, and the next work resumes the patrol.

Disabling the mode removes the patrol and produces a Chinese audit report with the alternatives, decision rationale, risks and any outstanding blockers. Session state lives outside the checkout under `~/.config/t3-workflow/autonomous/` by default, managed by `scripts/t3-autonomous-state.sh`.

## Verification & tests

Run the T3 Workflow suites from the repository root.

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
node --test plugins/t3-workflow/model-settings/test_i18n.mjs
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
bash plugins/t3-workflow/scripts/test-t3-handoff.sh
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge*.py'  # only the bridge
python3 -B -m unittest discover -s plugins/t3-workflow/observability
python3 -B -m unittest discover -s plugins/t3-workflow/retry
python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks
```

To test installation without changing active skills, pass `--target` with a temporary directory to the installer, then use the same target with `--check` and `--uninstall`.

## Related plugins

- [T3 Tri-Plan](../t3-tri-plan) — Stage 1: independent proposals, blind judging, design review and Trellis activation.
- [T3 CR Loop](../t3-cr-loop) — Stage 3: review rounds and the local stop, local merge and PR workflows.
- [Yoyo](../../README.md) — suite overview and installation ([简体中文](../../README_CN.md)).
- [ADR 001: agent architecture](../../docs/agent-architecture.md) and [ADR 002: execution policy](../../docs/execution-policy.md).
