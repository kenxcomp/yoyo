# T3 Workflow (`t3-workflow`)

A T3 Code-native orchestration plugin bundling six composable skills that work alongside [`t3-tri-plan`](../t3-tri-plan) and [`t3-cr-loop`](../t3-cr-loop) to form an end-to-end release-branch workflow:

```text
t3-branch-coordinator (interview, PR scope budget, UI mockups, 3-stage same-thread freshContext: true orchestration)
  └── medium/large/high-risk task session (same threadId, same worktree, worktree-private t3-workflow-state.json)
        ├── Stage 1: /t3-tri-plan       (triple-blind design + council review + Phase 6 activation -> PLAN_COMMIT_SHA)
        ├── [freshContext: true] Stage 2: /t3-tdd-adversarial (Steps 1–5.2) + Plan Calibration Gate (Step 5.2.5) -> IMPLEMENTED_SHA
        ├── [freshContext: true] Stage 3: /t3-cr-loop + exact PR-diff & SHA pre-push gate (loads Plan + t3-workflow-state.json)
        └── [on-demand / pre-settle] /t3-task-cleanup (restores full ownership manifest from t3-workflow-state.json)
```

## Local model settings

Ask T3 Code to open `/t3-model-settings`. The Chinese web panel uses the T3 capabilities supplied at launch, with a separate model and effort selector per role. Reopen to refresh the catalogue. Save a named preset, preview it and save to the selected scope. Use the reset icon to inherit a role again. Saving updates the next agent batch, including new stages and review rounds on an existing card. Active agents finish on their original models.

Requires Python 3.9+ (standard library). The launcher uses a random loopback port and a private browser link, and stops after 30 idle minutes. Preferences and presets live in `~/.config/t3-workflow/model-settings.json`. Project keys use the canonical Git common directory so linked worktrees share preferences. Thread and task keys additionally include the coordinator and unique task identifiers. Task settings require both a coordinator and task ID. A complete explicit ID pair supersedes an unrelated inherited workflow card and its pins. Conflicts with an explicitly supplied card or a partial ID pair stop dispatch. Clear the layer to remove them from local storage.

Per-role precedence is explicit invocation, task, thread, local project, native repository config, panel global, then native user config or built-in defaults. Plan and CR still require native onboarding and provider authorization. Their files are read-only inputs to the panel. The task card preserves scope IDs and explicit pins. Each new batch resolves the latest inherited choices before launch. Parallel slots and retries share an immutable selection receipt under `~/.config/t3-workflow/model-batches/`, keyed by project, thread, task and batch. Receipts record selected provider, model, effort and time. They do not prove that the provider executed a request. The next idle stage transition can change the child thread’s host.

Old workflow state and `T3_MODEL_SNAPSHOT` are accepted as scope hints. Earlier versions did not distinguish pins from defaults. Carry over only explicitly confirmed selections with `--override` when resuming old tasks. Use the original panel task ID if known. T3 handoff consults the new-thread role only on start.

See [launch instructions](skills/t3-model-settings/SKILL.md) for shell usage. Run `python3 -B -m unittest discover -s plugins/t3-workflow/model-settings` to verify settings and the native adapters.

## Persistent State (`scripts/t3-workflow-state.sh`)

Long-running tasks persist `taskMeta`, `mergeState`, `planCalibration`, `crState`, and `ownership` (`allDelegates[]`, `replaySlots[]`, `simulators[]`, `buildOutputs[]`) outside the working tree at `$(git rev-parse --git-dir)/t3-workflow-state.json`. It is isolated per linked worktree, invisible to `git status` and `t3-cr-state.sh tree-clean`, and lets Stage 2, Stage 3, and `/t3-task-cleanup` resume losslessly after `freshContext: true` or `/clear`.

```bash
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
```

## Autonomous / Overnight Mode (`scripts/t3-autonomous-state.sh`)

Opt-in unattended governance skill (`t3-autonomous-mode`, NEVER enabled by default). Persists state outside the working tree at `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<project-key>/sessions/<coord-key>.json` with per-project `git-common-dir` + per-coordinator isolation and Perl `flock` atomic writes:
- Registers a 1-hour T3 scheduled patrol (`schedule_task` / Universal ACP Fallback) to catch forgotten task reports, unblock verified low-risk gates, advance `READY=1` stages, and auto-merge whitelisted open PRs once GitHub Codex Review and required CI checks pass on exact `expectedHeadSha`; automatically deletes the scheduled task on disable.
- Auto-decides ONLY deterministic allowlisted low-risk categories (`cr-4r-known-risk`, `stage-advance-1-to-2`, `stage-advance-2-to-3`, `pr-auto-merge`, `low-risk-tech-confirm`) while hard-blocking all red-lines (`P0`, `P1`/`downgrade-p1`, `4h`, `4c`, `5a`, business-flow changes, `blocked-replan-required`, planning-only approvals, UI sign-off, non-whitelisted PR bases, force-push/destructive cleanup/production releases, or uncertain risks) into a pending-decisions queue.
- Outputs a structured Chinese audit report on disable (Checklist A auto-decisions, Checklist B pending high-risk decisions, and Patrol & Cleanup Receipt).

## Included Skills

| Skill | Role |
| --- | --- |
| `t3-model-settings` | Local model, effort and preset editor across the workflow. |
| `t3-handoff` | Sends a finalized design or plan to a coordinator, optionally starting a new thread. |
| `t3-branch-coordinator` | Bootstraps or binds `<TARGET_BRANCH>`, interviews requirements, runs dual-model UI mockups (`Gemini 4 Neon high` + `Claude Opus 5.5 high`) for UI changes, defines completion evidence, and launches governed top-level task sessions via `t3_thread_launch` with centralized dispatch & queued reporting. |
| `t3-tdd-adversarial` | Runs contract-first, process-isolated Red/Blue TDD in parallel worktrees (Blue: `Claude Opus 5.5 high`; Red: `Gemini 4 Hydrogen high`, escalating to `GPT-6.2 Sol high` for hardcore logic/strong-typing edge cases), enforces audited single net-patch allowlist gates, verifies per-ID observable red-to-green proof, routes heavy P0/P1 & `step-back` `/t3-cr-loop` fixes to Blue (while Host fixes small findings directly), and enforces exact PR-diff coverage & SHA refspec pushing. |
| `t3-task-cleanup` | Fail-closed, task-scoped post-merge wrap-up: enumerates tracked/untracked/ignored (`--ignored=traditional`) files before file-by-file cleanup, verifies authoritative T3 identity & exclusivity before removing ONLY this task's child worktrees, runs dry-run-checked scoped `worktree prune`, atomically deletes verified temp branches via `git update-ref -d`, shuts down/cleans unused session-owned simulators & `DerivedData` build roots, and reports `git status` + `df -h .`. |
| `t3-autonomous-mode` | Opt-in overnight/autonomous governance (never silent default): schedules a 1-hour anti-drop patrol (auto-deleted on disable), auto-decides strictly allowlisted low-risk gates (4r P0/P1-free risks, `READY=1` Stage 1→2 / 2→3 handoffs, and whitelisted PR auto-merges after clean GitHub Codex Review + CI on exact `expectedHeadSha`), queues all high-risk / business-flow / uncertain decisions safely without blocking independent branches, and emits a structured Chinese audit report on close. |

## Installation

Install all six skills into `~/.agents/skills/` (and optionally `~/.claude/skills/`):

```bash
bash plugins/t3-workflow/scripts/install-skills.sh
bash plugins/t3-workflow/scripts/install-skills.sh --target ~/.claude/skills
bash plugins/t3-workflow/scripts/install-skills.sh --check
```

To install the entire T3 Code suite from this repository:

```bash
bash plugins/t3-workflow/scripts/install-skills.sh
bash plugins/t3-tri-plan/scripts/install-skills.sh
bash plugins/t3-cr-loop/scripts/install-skills.sh
```
