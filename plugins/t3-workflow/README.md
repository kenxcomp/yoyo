# T3 Workflow (`t3-workflow`)

A T3 Code-native orchestration plugin bundling three composable skills that work alongside [`t3-tri-plan`](../t3-tri-plan) and [`t3-cr-loop`](../t3-cr-loop) to form an end-to-end release-branch workflow:

```text
t3-branch-coordinator (interview, PR scope budget, UI mockups, 3-stage same-thread freshContext: true orchestration)
  └── medium/large/high-risk task session (same threadId, same worktree, worktree-private t3-workflow-state.json)
        ├── Stage 1: /t3-tri-plan       (triple-blind design + council review + Phase 6 activation -> PLAN_COMMIT_SHA)
        ├── [freshContext: true] Stage 2: /t3-tdd-adversarial (Steps 1–5.2) + Plan Calibration Gate (Step 5.2.5) -> IMPLEMENTED_SHA
        ├── [freshContext: true] Stage 3: /t3-cr-loop + exact PR-diff & SHA pre-push gate (loads Plan + t3-workflow-state.json)
        └── [on-demand / pre-settle] /t3-task-cleanup (restores full ownership manifest from t3-workflow-state.json)
```

## Persistent State (`scripts/t3-workflow-state.sh`)

Long-running tasks persist `taskMeta`, `mergeState`, `planCalibration`, `crState`, and `ownership` (`allDelegates[]`, `replaySlots[]`, `simulators[]`, `buildOutputs[]`) outside the working tree at `$(git rev-parse --git-dir)/t3-workflow-state.json`. It is isolated per linked worktree, invisible to `git status` and `t3-cr-state.sh tree-clean`, and lets Stage 2, Stage 3, and `/t3-task-cleanup` resume losslessly after `freshContext: true` or `/clear`.

```bash
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
```

## Included Skills

| Skill | Role |
| --- | --- |
| `t3-branch-coordinator` | Bootstraps or binds `<TARGET_BRANCH>`, interviews requirements, runs dual-model UI mockups (`Gemini 4 Neon high` + `Claude Opus 5.5 medium`) for UI changes, defines completion evidence, and launches governed top-level task sessions via `t3_thread_launch` with centralized dispatch & queued reporting. |
| `t3-tdd-adversarial` | Runs contract-first, process-isolated Red/Blue TDD in parallel worktrees (Blue: `Claude Opus 5.5 medium`; Red: `Gemini 4 Hydrogen high`, escalating to `GPT-6.2 Sol high` for hardcore logic/strong-typing edge cases), enforces audited single net-patch allowlist gates, verifies per-ID observable red-to-green proof, routes heavy P0/P1 & `step-back` `/t3-cr-loop` fixes to Blue (while Host fixes small findings directly), and enforces exact PR-diff coverage & SHA refspec pushing. |
| `t3-task-cleanup` | Fail-closed, task-scoped post-merge wrap-up: enumerates tracked/untracked/ignored (`--ignored=traditional`) files before file-by-file cleanup, verifies authoritative T3 identity & exclusivity before removing ONLY this task's child worktrees, runs dry-run-checked scoped `worktree prune`, atomically deletes verified temp branches via `git update-ref -d`, shuts down/cleans unused session-owned simulators & `DerivedData` build roots, and reports `git status` + `df -h .`. |

## Installation

Install all three skills into `~/.agents/skills/` (and optionally `~/.claude/skills/`):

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
