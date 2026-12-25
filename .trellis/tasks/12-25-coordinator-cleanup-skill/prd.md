# PRD: Single-Coordinator Cleanup and Retire Skill (`/t3-coordinator-cleanup`)

Target branch: `main`. Baseline: `0979722708968e657e1c51ea92bbaac5cedc6edd`. Tier: high-risk, full TDD. Status: planning only.

The summary and the four sections from "Goal & User Scenario" through "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Create a new high-safety skill `/t3-coordinator-cleanup` (with deterministic Python inspection/planning CLI and full test coverage) that lets the user retire and clean up a single `$t3-branch-coordinator` thread together with all of its associated Workers (running `$t3-task-cleanup` + `archive`), its active and retired Dispatchers (`archive`), its Project Group (`group close`), and finally the Coordinator thread itself (`unpin` + `archive`), with strict zero-mis-cleanup provenance guarantees and an all-or-nothing preflight pause gate.

## Goal & User Scenario
When a release branch or feature Coordinator managed via `$t3-branch-coordinator` has completed its mission, the user opens THAT Coordinator thread and invokes `/t3-coordinator-cleanup` to cleanly retire the entire Coordinator unit (all associated Workers + Dispatchers + the Coordinator itself) in one guided, fail-closed flow without ever accidentally touching unrelated threads, other Coordinators, or other repositories.

## Locked Decisions
1. Single-Coordinator Authoritative Provenance (Zero Mis-Cleanup): `/t3-coordinator-cleanup` is strictly scoped to the CURRENT Coordinator thread (`CURRENT_THREAD_ID`). If invoked from a Worker, Dispatcher, or non-coordinator thread, it MUST fail closed immediately with zero mutations. Associated threads MUST be discovered exclusively from authoritative disk-backed records in the current repository: `.git/t3-project-groups-v1/groups/*.json` where `leadThreadId == CURRENT_THREAD_ID` (`tasks[*].workerThreadId`, `excludedWorkerThreadIds`, `activeDispatcherThreadId`, `retiredDispatchers`) and legacy `.git/t3-flow-v1/*.json` where `coordinator == CURRENT_THREAD_ID` (`thread`). Reuse existing `plugins/t3-workflow/sidebar/records.py` / `sidebar/archive.py` / `sidebar/layout.py` provenance & safety helpers where applicable so ownership logic stays single-sourced. NEVER guess or match threads by title/regex, and NEVER scan or touch other Coordinators or other repositories.
2. Strict Safety Default + All-or-Nothing Preflight Pause Gate: Before running ANY `$t3-task-cleanup`, `group close`, or `archive`, audit EVERY associated Worker, Dispatcher, and the Coordinator itself (live `t3_thread_read` status/active runs/pending requests, Git worktree cleanliness and unmerged commits, PR merge status, open `pendingCommands`/`openDecisions`/unconsumed receipts, active Autonomous Mode session or patrol schedule, and Coordinator worktree dirty state). If ANY blocker or unsafe condition exists anywhere under this Coordinator (any running/starting/queued thread, unmerged PR, unmerged local commits, dirty/unattributed worktree files, open commands/decisions, active autonomous session/patrol, or unsettled work), STOP IMMEDIATELY with ZERO cleanup and ZERO archive, present a complete structured blocker report to the user, and wait for the user's unified decision before touching anything.
3. Mandatory Dry-Run Confirmation + Strict Ordered Execution: Even when preflight is completely clean (or after the user explicitly resolves every blocker), display a complete Dry-Run verification plan (exact thread links, roles, branch/PR/worktree status, and exact ordered actions) and require explicit user confirmation before execution. Execute strictly in order: (a) Workers first — for each uncleaned associated Worker, run verified `$t3-task-cleanup` (reusing grouped `task.settle`/`freeze-cleanup` -> `settle-cleanup` when applicable, or verified legacy cleanup) and verify its clean receipt, then archive the Worker via `t3_thread_organize(action='archive', threadId=...)` with post-archive race verification (reusing `sidebar/archive.py`); stop immediately on any failure without force-deleting or archiving failed Workers; (b) Disable any attached Autonomous Mode session/patrol schedule and run `t3-flow.py group close --group "$GROUP_ID" --lead "$CURRENT_THREAD_ID"` (using `--force` ONLY when explicitly confirmed by the user after a blocker pause); (c) Archive Dispatchers (`activeDispatcherThreadId` and all non-archived `retiredDispatchers`) ONLY AFTER `group close` succeeds; (d) Coordinator self-retire last — emit the complete final summary (cleaned worktrees/branches, disk space, archived thread links, skipped/retained items) in chat FIRST, then unpin (if pinned) and self-archive (`t3_thread_organize(action='archive')`).
4. Skill Packaging & Concise Docs: Add `plugins/t3-workflow/skills/t3-coordinator-cleanup/SKILL.md`, register it in `plugins/t3-workflow/scripts/install-skills.sh`, update `README.md` / `README_CN.md` and `test_install.py`, and add a concise pointer in `t3-branch-coordinator/SKILL.md`. Keep `SKILL.md` concise and put deterministic preflight/plan/verification logic in testable Python modules/CLI.

## Non-Goals
- Do NOT perform cross-repository or cross-coordinator bulk scans.
- Do NOT bypass `$t3-task-cleanup` file-by-file, SHA, or exclusivity checks, and do NOT silently force-delete unmerged branches or dirty worktrees.
- Do NOT build an HTML UI for this skill (pure CLI + structured chat Dry-Run & confirmation).

## Remaining Assumptions
- If a Coordinator thread itself lives in a dedicated worktree (not the main repo root), preflight checks whether that worktree has uncommitted/unpushed changes and reports it as a blocker if dirty; never delete the main repository checkout root.
- If any associated Worker or retired Dispatcher is already archived on the host, record it cleanly as `already-archived` (idempotent) rather than failing.


## UI constraints (from the launch command)

No HTML UI; crisp Chinese/user-language Dry-Run verification table and blocker pause card in chat.

## Background (observed in the current code and host)

Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

### Ownership records
- B1. A Project Group is `<git-common-dir>/t3-project-groups-v1/groups/<slot>.json`. `leadThreadId` is the current Coordinator. `previousLeads[]` holds windows that lost the group by takeover. One thread leads at most one *active* group, but it can also be the lead of several *closed* groups in other slots.
- B2. `excludedWorkerThreadIds` is not stored. `communication/groups.py` `board` computes it from the tasks, the live flow records and the stored field `historicalExcludedWorkers`.
- B3. When a closed slot is bootstrapped again, `bootstrap` clears the record and carries over only bare thread IDs: `retiredDispatchers` and `historicalExcludedWorkers`. The earlier group may have had **another** lead. Nothing on disk then says which Coordinator owned those threads, and there is no task, worktree or cleanup record for them.
- B4. Flow records are `<git-common-dir>/t3-flow-v1/*.json`. A version 1 record has `coordinator == <thread ID>`. A version 2 record has `coordinator == groupScopeId` and belongs to a group task. An unbound record can have no `thread`.
- B5. `sidebar/records.py` already reads both stores without locks, keeps every unreadable file as an error, and gives roles by `(environment, thread)`: `lead`, `closed_lead`, `former_lead`, `legacy_coordinator`, `dispatcher`, `retired_dispatcher`, `worker`, `historical_worker`, `orphan_worker`. `open_work()` lists open commands, decisions, tasks, leftovers, refreshes, unreadable receipts and drift. `communication/drift.py` reports unconsumed receipts, unacknowledged deliveries and unfinished convergences. For a closed group, drift and receipt scans return nothing.
- B6. `sidebar/archive.py` holds the only Worker archive predicate (`archive_worker`) and the post-archive race check (`archive_check`). It accepts only a Worker with a confirmed grouped cleanup (`cleanupIntent.settled` and a bound `cleanupRunId` that is still the last run). It has no path for a version 1 Worker, a Dispatcher or a Coordinator.
- B7. The earlier sidebar feature states that it never archives a Coordinator or Dispatcher (`references/sidebar.md`, `t3-branch-dispatcher/SKILL.md`). This skill is the one new, separate path that may do so. Those documents must stay true for their own commands.

### Cleanup and close
- B8. Grouped cleanup is owned by the Dispatcher, the single writer. The Coordinator submits `task.settle` with `group submit`. The Dispatcher then runs `freeze-cleanup`, sends the cleanup message, `bind-cleanup`, `settle-cleanup`, host settle, `settle-cleanup --confirm-organized`, archives the Worker through `t3-sidebar.py archive-worker`, and runs `group complete`. This takes several turns of three threads, and the Coordinator is woken by a milestone.
- B9. `freeze-cleanup`, `cleanup-receipt`, `settle-cleanup` and `group submit` all need an active group. After `group close` no grouped cleanup is possible.
- B10. `group close` refuses open commands and open tasks unless `--force --reason`. It does not check decisions, unconsumed receipts or whether a `completed` task was ever cleaned. It also deletes the group bind key. It is idempotent for a closed group.
- B11. A task that delivered its PR has the live status `completed`, which counts as closed for `group close` although its Worker was never cleaned.
- B12. `$t3-task-cleanup` removes the task's **child** worktrees, temporary branches, simulators and build outputs. It never removes the Worker's own worktree or its task branch. The version 1 path sends the cleanup message from `coordinator-templates.md` Section C2 and has no machine receipt on disk.
- B13. The worktree-private workflow state in the Git directory of the Worker's worktree gives branch, target, stage, delegates and merge intent. `t3-workflow-state.sh check-stage-ready --for cleanup` is the existing gate.
- B14. Autonomous sessions live outside the repository and are read with `t3-autonomous-state.sh status|show`. For a group that is already closed the status command reports the session as inactive, so a session must be found and disabled **before** the group is closed. The patrol is a T3 scheduled task whose ID is in the session.

### Host behavior (read from the installed T3 Code build and from live reads)
- B15. `t3 thread show --json` and `t3_thread_read` return `archived`, `settled`, `status`, `activeRunId`, `latestRunId`, `runCount`, `pendingRequestCount`, `worktreePath` and `branch`. They do not return `pinned`. Rows of `t3 thread list` and `t3_thread_list` have `pinned`, `waitingForInput` and `pendingBackgroundTasks`, and leave out archived threads.
- B16. Archive cancels queued and preparing runs of the thread, archives its side chats, stops its PR watches, detaches the provider session and revokes its MCP credential. A Coordinator that archives itself therefore loses its tools at once. Nothing after that call can be relied on to run or be checked, so it must be the last call, and everything the user needs must already be visible. This comes from reading the build, not from a live self-archive.
- B17. Text that an agent writes before a tool call may reach the user only as a one-line summary. The `send_to_user` tool shows a message in full during a turn. Without that tool, the final summary must still be readable before the archive.
- B18. The Coordinator is itself running during preflight and execution, so its own active run is not a blocker. Its other work is: pending requests, live delegated children, background tasks and queued messages.
- B19. A Worker can live in another T3 environment (`remote-legacy`). Its thread is read with that `environmentId`. Its Git worktree cannot be inspected from this machine.
- B20. Repositories merge PRs by merge commit, squash or rebase. An ancestor check alone reports a squash-merged branch as unmerged.

## Functional requirements

### R1. Identity and scope
- R1.1 The CLI takes the current thread ID and works only in the repository of the current directory. The thread must be the current lead of at least one group (active or closed) or the coordinator of at least one version 1 record. A former lead, Dispatcher, Worker, orphan, conflicting role or unknown thread is refused with a reason, an empty plan and no host call.
- R1.2 The owned set is built only from the records in Locked Decision 1. It contains every thread at most once, with its role and the record that proves it. Titles, sidebar groups, listings and thread parents never add a thread.
- R1.3 Any unreadable record in this repository, a role conflict, or a thread that is also claimed by a record of another Coordinator in this repository blocks the whole run.
- R1.4 Threads known only through carried-over IDs (B3) have no proof that this Coordinator owned them. The design must define a treatment that keeps Locked Decision 1 and never cleans or archives a thread whose ownership or cleanup is not proven.

### R2. Preflight
- R2.1 Preflight is read-only and covers every owned thread, every owned group and record, every owned worktree that exists on this machine, PRs, Autonomous sessions, scheduled tasks and the Coordinator's own thread and worktree.
- R2.2 The result is `clean`, `blocked` or `refused`. Every blocker has a stable code, the thread or record, evidence, a plain explanation and the possible next steps. All blockers are reported together, never only the first.
- R2.3 Missing, stale, contradictory or unparsable evidence is a blocker and never counts as clean.
- R2.4 One blocker anywhere stops everything: no cleanup, close, disable, unpin or archive.
- R2.5 Merge proof must handle merge commits, squash and rebase merges without treating unknown state as merged.
- R2.6 The design must say which blockers the user may accept and which can only be fixed. Accepting one never lets a dirty worktree, unmerged branch or running thread be deleted, archived by force or skipped silently.

### R3. Plan and confirmation
- R3.1 The Dry-Run lists each thread with link, role, branch, PR, worktree and status, then the exact ordered actions and what stays (for example the Worker's own worktree and task branch, B12).
- R3.2 The confirmation is bound to the exact plan and evidence that the user saw. If the owned set, the records or relevant live state changed, the confirmation is void and preflight runs again. Changes that the confirmed plan itself makes do not void it.
- R3.3 Nothing, including Autonomous Mode or a standing rule, can confirm on the user's behalf.

### R4. Execution
- R4.1 The order of Locked Decision 3 is enforced by code, not only by prose. A later phase is refused until the earlier phase is proven from records and fresh host reads.
- R4.2 Execution spans several turns (B8). It resumes after an interruption, a restart or a lost context from durable facts, does not repeat a finished step and never skips an unfinished one.
- R4.3 Grouped cleanup goes through `task.settle` and the Dispatcher. The Coordinator never writes grouped flow or cleanup state. A Worker already archived by the Dispatcher is accepted.
- R4.4 Each archive has a fresh predicate just before the call and a race check after it (except the Coordinator's own, B16). A failure stops the run.
- R4.5 `--force` for `group close` is used only for blockers that the user accepted explicitly, with a reason that names them.
- R4.6 The final summary is shown in full before `unpin` and self-archive.

### R5. Packaging
- R5.1 The skill, its runtime modules and references are registered in `scripts/install-skills.sh` and covered by `tests/test_install.py`.
- R5.2 `README.md`, `README_CN.md`, both plugin READMEs, `references/sidebar.md` where its statements change, and a short pointer in `t3-branch-coordinator/SKILL.md` are updated. English and Chinese stay in step.
- R5.3 `SKILL.md` stays short. Contracts live in one reference file and in code.

## Compatibility
- Existing commands, schemas, record versions, receipts, lock order and exit codes do not change. `test_groups.py`, `test_flow.py`, `test_reconcile.py` and the sidebar suites stay green without weakened assertions.
- `t3-flow.py` does not import the new module. New code reuses `sidebar/` and `communication/` readers and does not copy their predicates.
- Python 3 standard library only. No new dependency.
- Rollback is removing the skill and its modules. It leaves no new state that older versions must understand.

## Acceptance criteria
- AC1. From a Worker, Dispatcher, former lead, unrelated thread or folder outside Git, the CLI refuses with no planned action.
- AC2. With two Coordinators in one repository, a run for one never lists, blocks on state of, or acts on threads owned only by the other. A shared thread blocks.
- AC3. Every blocker class in Locked Decision 2 has a test in which it alone turns an otherwise clean unit into `blocked` with zero actions. Several at once are all reported.
- AC4. Missing or malformed host, Git or PR evidence blocks.
- AC5. A clean unit gives the ordered plan Workers, Autonomous disable and `group close`, Dispatchers, Coordinator. Each phase is refused when an earlier one is not proven.
- AC6. A changed record, new run, new thread or dirty file after confirmation voids it before the next mutation.
- AC7. Already archived Workers and Dispatchers are reported as `already-archived` and are not called again.
- AC8. A run interrupted after every single step resumes to the same end state with no repeated mutation.
- AC9. A message that arrives during a Worker or Dispatcher archive is found, the thread is restored, and the run stops.
- AC10. Version 1 Coordinators, closed groups, remote Workers and squash-merged PRs have defined, tested outcomes.
- AC11. Installer, install tests, READMEs and pointers are updated. All suites named in `CLAUDE.md` pass on the final HEAD.

## Open technical questions for the design
1. Where evidence is collected and how the CLI trusts it: saved host files as in `t3-sidebar.py`, or direct `t3` CLI calls.
2. Whether execution state needs a private file (plan digest, confirmation, step receipts) or can be derived from records and host reads. If a file is needed: location, format, lifetime and recovery.
3. How a version 1 Worker cleanup is proven without a machine receipt (B12), so that its archive has the same strength as the grouped one.
4. Treatment of carried-over IDs (R1.4), closed groups led by the current thread, and tasks that were never bound to a Worker.
5. What evidence proves "merged" for a task with a PR, a local-only task and a rejected or abandoned task.
6. How user acceptance of blockers is recorded, bound and limited (R2.6, R4.5).
7. How the last step stays correct when the self-archive ends the session immediately (B16, B17).
