# Cleanup targets and persistent preferences

Task `cleanup-targets-and-preferences`, group `g-15c500ac49b5`, base `origin/main` at `2351358c7888108bd58e5f1683ef235571d1f3c5`.
Workflow tier `tdd`, review tier of Stage 3 `high-risk`.

## 1. Goal and user scenario

Add optional cleanup of associated task worktrees, local task branches, and remote task branches to both /t3-task-cleanup (both standalone invocation inside a task worktree and coordinator/dispatcher task.settle) and /t3-coordinator-cleanup, backed by independent persistent user preferences and a multi-select prompt with a 'do not ask again' option.

Today both workflows keep the task's own worktree, its local branch and its remote branch in every case. After a merge the user
removes them by hand, once per task. The user wants to choose this once per workflow and still never lose unmerged work.

## 2. Locked Decisions (verbatim, aligned with the user)

1. Two independent preference profiles: persist separate cleanup target preferences for taskCleanup ($t3-task-cleanup / task.settle) and coordinatorCleanup ($t3-coordinator-cleanup), each storing three boolean target toggles (worktree, localBranch, remoteBranch) plus dontAskAgain (boolean). For example, users may configure taskCleanup to delete worktree + local branch + remote branch while configuring coordinatorCleanup to delete worktree only and keep branches.
2. Layered persistence & management surfaces: store both preference profiles in ~/.config/t3-workflow/strategy.json (policy/preferences.py), defaulting to the global scope with optional per-project overrides, preserving backward compatibility with existing strategy.json files. Expose management via both t3-policy.py CLI commands (read/set/clear/reset) and the /t3-model-settings web panel (view, edit, and reset both global and project overrides in zh-CN/en).
3. Multi-select prompt & retirement safety gate: when dontAskAgain is not enabled for the active workflow, prompt the user with a multi-select choice covering: delete associated task worktree, delete local task branch, delete remote task branch, and remember this selection and do not ask again (falling back cleanly to compact numbered options on hosts without multi-select UI). In /t3-coordinator-cleanup, saving dontAskAgain ONLY skips the cleanup-target option picker — it MUST still display the full Dry-Run (explicitly listing which Worker worktrees, local task branches, and remote task branches will be removed vs retained, enforced in mustInclude) and enforce the existing human confirmation-code gate before any destructive step.
4. Full-context execution: for coordinator task.settle and /t3-coordinator-cleanup, execute Worker task worktree, local branch, and remote branch deletion from the external main checkout context AFTER the Worker completes internal cleanup and is settled/archived. For standalone /t3-task-cleanup invoked directly inside the task's own worktree when self-worktree deletion is selected, perform host worktree and local branch removal as the very final atomic step via git -C <MAIN_ROOT> ONLY after all safety checks, cleanup audits, workflow state updates, and df -h . reporting finish, and inform the user that the thread's worktree has been removed and the thread should be closed/archived.
5. Strict fail-closed safety guardrails: in every mode, NEVER delete a task worktree or local/remote branch if merge is not proven (missing mergeProof), if the worktree has uncommitted/untracked changes or uncleaned state, if the branch is protected (main, master, <TARGET_BRANCH>, or checked out in another active worktree), or if origin/<branch> HEAD has diverged from the verified merged HEAD SHA. Retain any unsafe item and report the exact reason. Delete local branches atomically via git update-ref -d <ref> <expectedSha>. Treat an already-deleted remote branch (e.g. GitHub auto-delete after PR merge) as an idempotent skip and report it clearly.

## 3. Non-Goals (verbatim)

No auto-cleanup on PR creation; never delete the Coordinator's own checkout; no forced deletion of unmerged branches or dirty worktrees; no Windows native adaptation (handled in a separate phased track); do not weaken existing child delegate worktree, temporary branch, simulator, DerivedData, or peer-inquiry cleanup safety rules.

## 4. Remaining Assumptions (verbatim)

When no preference is configured, always prompt; reuse the existing /t3-model-settings card/form design system (model-settings/web/index.html, ui-mode.js, style.css, i18n.js) without a separate Step 2a visual mockup gate. Target CR tier for Stage 3 is high-risk.

## 5. UI constraints (verbatim)

Reuse the existing /t3-model-settings web panel layout, card/form components, CSS tokens, and zh-CN/en i18n conventions (model-settings/web/index.html, ui-mode.js, style.css, i18n.js). Support viewing, editing, and resetting taskCleanup and coordinatorCleanup preferences across global and project scopes.

No existing UI is removed or redesigned, so no old layout, pixel or snapshot test becomes obsolete.

## 6. Requirements

IDs are stable. Paths are relative to `plugins/t3-workflow/`.

### Preferences

- **R1** Each profile has exactly the booleans `worktree`, `localBranch`, `remoteBranch`, `dontAskAgain`. The profiles never influence each other.
- **R2** Only the scopes `global` and `project` can hold a profile. `thread` and `task` are refused. A project override wins over global. The design states whether an override replaces the whole profile or single fields, and the CLI, the panel and the prompt show the same effective value and its source.
- **R3** Writes use the existing lock, revision check and atomic replacement of `strategy.json`. A stale revision is refused and changes nothing. Every other field in the file, also an unknown one, stays as it is.
- **R4** An existing `strategy.json` without the new fields stays valid and means "not configured". A file with the new fields must not break the readers of the installed older version, which tolerate unknown layer keys.
- **R5** An invalid stored profile never permits a deletion and never skips a prompt. It must not block an unrelated reader such as a launch, the strategy or the WIP cap.
- **R6** `scripts/t3-policy.py` reads, sets, clears one scope and resets a profile with JSON output. The panel views, edits and resets both profiles in the global and in the project scope in zh-CN and en.

### Choice of targets

- **R7** Without a valid effective profile with `dontAskAgain: true` the user is asked. The prompt has the four choices of decision 3, starts from the saved values if there are any, and falls back to numbered options. "Nothing" is a valid answer.
- **R8** No answer, an unclear answer, autonomous mode, a standing rule, a schedule or another agent never selects a deletion. In these cases the targets stay, unless a saved profile with `dontAskAgain: true` selects them.
- **R9** In a Project Group only the Main Window asks. The chosen targets travel in the frozen `task.settle` command, so that the Dispatcher and the executor use exactly what was chosen. A command without targets, for example one from an older version, deletes none of the three.
- **R10** In `/t3-coordinator-cleanup` the targets are part of the confirmed plan. A change of the targets or of the facts behind them after the Dry-Run voids the confirmation. The code gate is unchanged for every value of `dontAskAgain`.

### Execution

- **R11** One shared executor decides and executes for all three entries: standalone, `task.settle` and retirement. The skills contain no second copy of its checks.
- **R12** It runs from the main checkout, never from inside the worktree that it removes. It checks everything again immediately before each deletion.
- **R13** Merge proof uses the existing definition (`retirement/gitfacts.py`: `ancestor`, `merged_pr`, `exact_content`). An open PR, commits after the merge, an unreadable repository or missing evidence is no proof.
- **R14** Retained, with an exact reason code for each item: no merge proof; tracked or untracked changes; unfinished cleanup or an open resource in the workflow state; a protected branch (`main`, `master`, the target branch, the default branch of `origin`); a branch that another worktree has checked out; a moved local tip; a remote tip other than the verified merged head; a locked worktree; a worktree that is the main checkout, belongs to another repository or is used by another thread or task; a target on a linked machine.
- **R15** Ignored files in a worktree that will be removed are never lost silently. The design states which of them block the removal and how the rest is shown before the deletion.
- **R16** Order per task: worktree, then local branch, then remote branch. A retained worktree also retains its local branch, because the branch is still checked out. The remote decision is independent of the local result.
- **R17** The local branch is deleted with `git update-ref -d <ref> <expectedSha>`. The remote branch is deleted only with a compare on the server side, so that a push between check and deletion wins. A remote branch that is already gone is reported as skipped, and an unreachable remote as retained.
- **R18** Every step is idempotent and can continue after a crash between any two deletions. The workflow state lies in the private Git directory of the worktree and disappears with it. Facts that a later step needs are kept outside of it before the first deletion.
- **R19** The result lists per target `deleted`, `skipped` or `retained` with path or ref, SHA and reason. It reaches the user in the settlement milestone, the final summary of the retirement or the standalone report.

### Entries

- **R20** `task.settle`: the Worker cleans up inside its worktree, the settlement and the archive finish as today, and then the Dispatcher runs the executor. A retained item or a failure of the executor never undoes or blocks the settlement.
- **R21** Retirement: the deletions are steps of phase A after `archive-worker`. The Dry-Run lists every planned removal and everything that stays with its reason, and `mustInclude` enforces both. The final summary contains the results. The CLI itself still runs no Git write command. It returns the executor as a command action.
- **R22** Retirement after a removed worktree: later `next` calls and a new preflight recognize the removed worktree as reclaimed and do not raise `worktree_missing` or void the confirmation.
- **R23** Standalone: the removal of the own worktree is the last command of the run, after the audit, the state update and `df -h .`. Then the user is told that the worktree is gone and the thread should be closed or archived. Nothing runs in the removed directory afterwards.
- **R24** Tasks on a linked machine and tasks in another repository keep their existing cleanup lane. The executor acts only in the repository that owns the worktree on this machine.

## 7. Business behavior

| Behavior | Kind | Owner | Input and observable output |
| --- | --- | --- | --- |
| Own worktree, task branch and remote branch stay after a cleanup | changed | all three entries | Stay without a selection. Removed with a selection and all checks passed |
| `stays` lists the Worker's worktree and branch | changed | `retirement/plan.py` | Lists only what the plan keeps, with the reason |
| Skill rules "never delete a Worker's own worktree or its task branch" and "never remove the host's own active worktree" | changed | both cleanup skills | Limited to the case without a selection or with a failed check |
| Confirmation code, `mustInclude`, one use of confirmed actions | retained | `retirement/` | Unchanged for every preference |
| Child worktrees, temporary branches, simulators, build outputs, peer resources | retained | `t3-task-cleanup` | Unchanged rules and receipts |
| Settlement, correction of receipts, archive guard | retained | `communication/`, `sidebar/` | Unchanged answers |
| `check-inputs` before the first deletion of a Worker | retained | `retirement/gitfacts.py` | Unchanged digest for unchanged inputs |
| Strategy, UI design, metrics and WIP cap in `strategy.json` | retained | `policy/preferences.py` | Unchanged values and revisions |
| Coordinator checkout is never removed | retained | `retirement/plan.py` | Always listed in `stays` |

No behavior is retired without a replacement.

## 8. Constraints

- Python standard library only, `python3 -B`, macOS and Linux. No Windows work.
- Production files stay below about 500 lines. `retirement/preflight.py` (500), `retirement/execute.py` (491), `retirement/evidence.py` (486) and `retirement/plan.py` (455) are at the limit.
- Lock order of `references/communication.md` stays valid. No lock is held during a network call.
- The installed plugin runs from a versioned copy. Sessions of an older version can read the same `strategy.json`, group records and frozen commands.
- English for artifacts and messages between agents. Only the Main Window or a standalone session speaks with the user, in the user's language.
- Private paths, tokens and provider configuration stay out of published files.

## 9. Acceptance criteria

- **AC1** (R1-R5) Unit tests for `policy/preferences.py`: independent profiles, global default with project override, validation, atomic locked save, revision conflict, clear and reset, old and damaged files.
- **AC2** (R6) CLI tests for `scripts/t3-policy.py`: read, set, project override, clear and reset.
- **AC3** (R6) Backend and frontend tests of the panel: view, edit, save and reset of both profiles in both scopes, in zh-CN and en.
- **AC4** (R11-R19) Unit and integration tests of the executor with real Git repositories and a local bare remote: each removal, the idempotent skip of a missing remote branch, a crash between steps, and retention for every reason in R14.
- **AC5** (R7, R10, R21, R22) `test_retirement_*`: preflight, Dry-Run with `mustInclude` for planned and retained items, code gate with `dontAskAgain: true`, execution in phase A, and a later `next` after the worktree is gone.
- **AC6** (R9, R20, R23) Settlement and task-cleanup tests: removal after the settlement from outside, a command without targets, and the standalone final step with retention.
- **AC7** The existing suites `test_retirement_*`, `test_settlement*`, `test_webpanel.py` and the strategy and policy tests pass on `FINAL_SHA`.
- **AC8** (R7, R8, R20, R21, R23) `t3-task-cleanup/SKILL.md`, `t3-coordinator-cleanup/SKILL.md`, `t3-branch-coordinator/SKILL.md`, `t3-branch-dispatcher/SKILL.md` and `references/coordinator-cleanup.md` describe the same rules. READMEs in both languages stay in sync where they mention the behavior.

## 10. Open questions

None for the user. The design settles the profile merge rule (R2), the treatment of ignored files (R15) and the place where the facts for a later step are kept (R18).
