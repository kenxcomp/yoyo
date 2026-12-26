# PRD: Fix Coordinator Cleanup Evidence Validation, Pagination Drift & Settled-Task Leftover Blockers

Target branch: `main`. Baseline: `573e03dd88aa2cdc423e30eaa158f67e9763d84b`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Goal & User Scenario" through "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Fix three production blockers in /t3-coordinator-cleanup and Project Group settlement lifecycle reported from a real 31-task long-lived coordinator retirement.

## Goal & User Scenario
When retiring a long-lived Project Group coordinator via /t3-coordinator-cleanup, automated preflight and retirement must not permanently dead-end due to (1) valid T3 Code threads where monotonic run ordinal exceeds runCount, (2) unrelated concurrent project activity shifting total thread count during multi-project pagination, or (3) historical stale held commands, open decisions, and unconsumed pub-* receipts left behind on tasks that are already merged and settled.

## Locked Decisions
1. Bug 1 — Fix monotonic ordinal > runCount false rejection (plugins/t3-workflow/retirement/evidence.py:148):
   - In T3 Code, latestRunId's ordinal is a monotonic counter while runCount can be strictly smaller than ordinal (e.g., cancelled/skipped/compacted runs; observed ordinal:357 vs runCount:354).
   - Remove the false require((last or 0) <= thread['runCount']) rejection while preserving non-negative runCount validation and unreadable latestRunId ordinal rejection.
   - Audit every runCount-vs-ordinal comparison across retirement/ and sidebar/ (including facts.py, plan.py, sidebar/archive.py) so ordinal > runCount neither falsely blocks retirement nor misclassifies lost_message/newer_run; preserve delta-based post-archive detection (before vs after runCount/latestRunId).
2. Bug 2 — Fix multi-project listing pagination scope & concurrent total drift (plugins/t3-workflow/retirement/evidence.py:92-94, 157-160):
   - Scope listing requests to known relevant projectId(s) (e.g., group['project'] and any cross-repo targetProjectId when all owned threads have known projects) instead of blindly requesting allProjects=true across thousands of unrelated threads, falling back to allProjects=true only when owned threads lack a known projectId.
   - In _read_listing, tolerate concurrent total drift caused by unrelated threads being created/archived mid-pagination when pagination cleanly reaches cursor exhaustion (nextCursor is None) and no contradictory row conflict exists for any single threadId, while still failing closed on truncated/incomplete pagination (non-null nextCursor, malformed pages, or conflicting rows for the same threadId) and retaining individual per-thread t3_thread_read verification for every owned thread.
3. Bug 3 — Cleanly close settled-task leftovers going forward AND unblock historical settled-task leftovers in preflight with explicit user acceptance:
   - Going forward (communication/group_receipts.py settle_cleanup): when a task transitions to status == 'settled' (cleanupIntent.settled == True) for ALL tasks (both normal and cross-repo), automatically supersede/close prior held commands, stale open decisions, and unconsumed pub-* publication receipts strictly belonging to that settled task, preserving full audit trail metadata (e.g., superseded/closed reason & timestamp; never deleting audit records).
   - For existing/historical groups in retirement/preflight.py: when a stale held command, open decision, or unconsumed pub-* receipt belongs strictly to a task already proven status == 'settled' with cleanupIntent.settled == True (and not actively needed by pending cleanup), expose an explicit user acceptance decision (abandon-at-close / acknowledge) instead of hard-blocking with decisions: [].
   - When such settled-task leftover blockers are accepted by the user (or already superseded), clear their cascading worker_reached blockers on that settled/archived Worker so retirement can complete cleanly in one confirmation flow.
   - Never relax blockers for genuinely open/unsettled tasks, active non-held commands, active non-pub receipts (result/cont/cleanup), or unmerged/uncleaned worktrees.

## Non-Goals
- Do not weaken safety gates for genuinely open tasks, active/claimed commands, unmerged branches, dirty worktrees, or active worker runs.
- Do not silently delete historical audit records or silently auto-ignore unacknowledged historical leftovers in preflight.
- Do not break existing t3-coordinator-cleanup CLI/plan schema compatibility, sidebar archive-check safety, or cross-repo retirement hooks.

## Remaining Assumptions
- Keep the entire fix within a cohesive single-PR budget under plugins/t3-workflow/{retirement,communication,sidebar,references}/ and corresponding tests.
- CR tier for this task is standard (CR_LOOP_TIER=standard).

## Completion evidence (from the launch command)
- New unit and contract tests proving valid T3 threads with monotonic ordinal > runCount pass retirement evidence loading while negative runCount and unreadable latestRunId remain rejected and post-archive delta detection stays intact
- New unit and contract tests proving project-scoped thread listing when projectIds are known, fallback when unknown, tolerance of concurrent total drift across exhausted pages (nextCursor is None), and fail-closed rejection of truncated pages or duplicate conflicting thread rows
- New unit and contract tests proving settle_cleanup supersedes or closes prior held commands, stale open decisions, and unconsumed pub-* receipts for newly settled tasks (preserving audit trail) without touching active tasks, AND proving retirement preflight offers explicit abandon-at-close or acknowledge decisions for historical settled-task leftovers and clears cascading worker_reached once accepted while keeping blockers strict for unsettled tasks
- Existing regression suites pass cleanly on FINAL_SHA: plugins/t3-workflow/tests/test_retirement_*.py, test_groups.py, test_flow.py, test_sidebar*.py, test_reconcile.py, test_drift.py, and test_cross_repo*.py
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 /t3-cr-loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed in the current code and records)

Paths are relative to `plugins/t3-workflow/`. Line numbers are those of the baseline. Verify each before relying on it.

- B1. Shape of the real incident. All 31 tasks of the group are `local-v2`, `settled`, with `cleanupIntent.settled: true`. What still blocks is: three `held` commands (`reconcile.confirm`, `task.steer` and an earlier `task.settle` whose task was later settled by another `task.settle`), six open decisions of settled tasks (three relayed by the Dispatcher and three Worker pauses, one third of them with a `pauseKind`), and five `pub-*` receipts that `continuation.classify_receipt_state` calls `actionable`. All result receipts are consumed or superseded, and no outbox item is undelivered. All held commands were claimed in the current Dispatcher epoch and have an `error` text that explains the hold. Never copy these records or their texts into the repository.
- B2. `runCount` and ordinals. `retirement/evidence.py` `_read_thread` rejects `ordinal(latestRunId) > runCount`. `retirement/facts.py` `WorkerView.lost_message` and `sidebar/archive.py` `_state_failures` compare `runCount` with an ordinal in the other direction to find a message that an archive cancelled. `retirement/plan.py` `_worker_changes` and `sidebar/archive.py` `archive_check` compare two observations of one thread. The other uses of an ordinal order runs of one thread and never read `runCount`.
- B3. Listing. `evidence.requests` asks for one `allProjects` listing per environment with the subject `*`. The readers use `evidence.get("listing", "*", environment)` in `facts.Unit.row`, `Unit._cross_check` and the problem reports. `Unit._cross_check` reports every unarchived owned thread that is not in the listing. `Unit.children` finds working children of the Coordinator that the unit does not own, over all listing rows. A `delegate_task` child can live in another project. The host has no filter by parent thread. The request table in `references/coordinator-cleanup.md` section 2 already allows a project ID as listing subject.
- B4. Where projects are known. A group record has `project`. A flow record has `host: [environmentId, projectId]`. A declared cross-repo task has a frozen `crossRepo.projectId`, readable with `crossrepo.guard.frozen_target`. A `remote-legacy` task without a declaration names no project. A version 1 record has `host` but no group. `t3_thread_read` shows `thread.projectId`.
- B5. Pagination. The cursor of `t3_thread_list` is a numeric offset. A page does not show which cursor requested it. A thread that is created or archived between two pages can repeat a row or skip one. `t3 thread list --json` returns a plain array without `total`. `sidebar/observations.py` has its own completeness rule for the tidy tool, which is not part of this incident.
- B6. `settle_cleanup` sets `cleanupIntent.settled` and `status: "settled"` in the group transaction after `--confirm-organized`. The own cleanup command is still open at that moment, and `group complete` finishes it later. Only declared cross-repo tasks run `crossrepo.guard.close_questions`, which supersedes open decisions by `taskId` and undelivered question notifications. A decision can also belong to a task only through its `commandId`, which `sidebar/archive.py` `_decision_reaches` accepts.
- B7. Command statuses. `TERMINAL_COMMAND_STATUSES` is `completed` and `rejected`. `sidebar/records.py` counts any other value as open, also in an installed older version. `_finalize_command_completion` overwrites `error` when an error text is passed. A command may carry `permitCommittedAt`, `permitEpoch`, `standingPermit`, `holdReasons` and `heldAt`. `group claim` takes a held command over in a later epoch, and never again in the same epoch.
- B8. Publication receipts. A `pub-*` file is an immutable Worker sidecar. Its state follows from the flow record: `settledPublications[]` (written only after the local and remote verification of `communication/reconcile.py`) means consumed, and `rejectedReceipts[]` means superseded. A `remote-legacy` or `local-direct-legacy` task has no flow record. An unfinished `pendingGroupConvergence` keeps a task open and owns its commands and decisions. The lock order is `repo_groups -> group -> task`.
- B9. Preflight. `_item` gives `open_command` no decision while the group still needs a cleanup, because the wake for that cleanup would make the Dispatcher execute the command too. `_receipts` gives `receipt_unconsumed` no decision in an active group. `_reached` adds `worker_reached`, whose only decision is `retain`, for every unarchived Worker with an open command or decision. A retained Worker is never archived, so the retirement cannot archive a settled Worker with such a leftover.
- B10. Phase A archives Workers before phase B closes the group. `phases.archive_failures` runs the shared predicate `sidebar/archive.py` `worker_failures` again directly before each archive, and an open command or decision that reaches the Worker fails it (`archive_unproven`). So an accepted leftover is still open on disk at that moment. `execute._compare` evaluates the unit again before every step with the stored acceptances. `plan._group_changes` treats any change of `decisions`, or of a command that this confirmation did not submit, as `confirmation_void`. A settlement inside a confirmed run can now make such a change itself.
- B11. `archive-worker` and `tidy` of `scripts/t3-sidebar.py`, `group board`, `records.idle` and the reporting guard read the same commands, decisions and receipts. They must agree with the new state of a settled task.
- B12. A `pub-*` receipt can arrive after the settlement. Nothing at settlement time can supersede it.

## Requirements

- R1 (Bug 1). A thread whose last ordinal is higher than `runCount` is valid evidence for the Coordinator, a Worker and a Dispatcher. A missing, negative, boolean or non-integer `runCount` and a `latestRunId` without a readable ordinal stay unusable with their present codes. `ordinal > runCount` alone yields neither `lost_message` nor `newer_run`. The before-and-after checks of an archive and of a confirmed plan keep finding a new, lost or changed run also for such a thread. State which cases an absolute comparison can no longer show, and never report them as proven.
- R2 (Bug 2, scope). One listing per environment and known relevant project. If the project of any owned thread of an environment is unknown, that environment uses the one `allProjects` listing. The rules that use listing rows (`row`, cross-check, children, pinned state, sidebar group) keep their fail-closed behavior over the union of the listings. Say explicitly what happens to a working child of the Coordinator in a project that is not listed, and to an owned thread whose real project differs from its record. Neither may silently pass a check that blocks today, and neither may create a permanent dead end.
- R3 (Bug 2, pages). Different totals on the pages, or a total that differs from the number of rows, are no failure when the chain of pages is complete and all rows of one thread agree. A last page with a cursor or without the field `nextCursor`, an earlier page without a cursor, a malformed page or total, and two different rows of one thread stay unusable. An owned unarchived thread that no row shows stays `evidence_missing`.
- R4 (Bug 3, settlement). The transition to `settled` closes, in the same step and exactly once, the `held` commands, open decisions and unconsumed `pub-*` receipts of this task, for each transport mode. It records reason, time and the settling command, keeps the earlier hold reason, error and permit data, deletes no file and does not claim that a publication was verified. It changes nothing of another task, no command in another status, not the cleanup command itself, no `result-*`, `cont-*` or `cleanup-*` receipt, and nothing that an unfinished convergence owns. A replay or a crash between the steps ends in the same state. The result must be readable by the present record readers and safe for an older installed version.
- R5 (Bug 3, preflight). For a task with `status == "settled"` and `cleanupIntent.settled == true`, and no unfinished work beside it, a `held` command and an open decision offer `abandon-at-close`, and an unconsumed `pub-*` receipt offers `acknowledge`, in an active group too, and also while another task of the group still needs its cleanup, unless that cleanup needs the item. Without the acceptance they block as today. The blocker codes, subjects and the `CODE:SUBJECT` form stay unchanged.
- R6 (Bug 3, cascade). When every item that reaches a settled Worker is such a leftover and each is accepted, the Worker has no `worker_reached` blocker, needs no `retain`, and is archived in the same confirmed run. One unaccepted or unqualified item keeps `worker_reached`. The predicate that runs directly before the archive accepts exactly the accepted leftovers of this confirmation and nothing else. The stand-alone `archive-worker` and `tidy` never accept them.
- R7. A confirmed run stays valid when its own cleanup supersedes leftovers of the task that it settles, and is still void for every other change of commands, decisions or flow records.
- R8. The contract `references/coordinator-cleanup.md` (sections 1 to 5), the settlement text in `references/communication.md` or the skill that describes it, and `references/cross-repo.md` match the new behavior. No JSON schema of commands, notifications or receipts changes unless a design shows that it must.

## Acceptance criteria

- AC1. With `ordinal 357`, `runCount 354` for the Coordinator, a Worker and the Dispatcher, `preflight` is clean and the complete run reaches `done`. Negative, boolean and missing `runCount` and an unreadable `latestRunId` stay blocked.
- AC2. For such a thread, a message that arrives during the archive still gives `unarchive-worker` and `new_run`, and an unexpected run after the confirmation still gives `confirmation_void`.
- AC3. `scope` requests exactly the known projects, also with a declared cross-repo Worker, and one `allProjects` listing when a project is unknown. The request count and arguments are asserted.
- AC4. Pages with different totals and a clean end pass. A pending cursor, a missing `nextCursor`, a malformed page, two contradictory rows of one thread and an absent owned thread each block with the present code.
- AC5. After `settle_cleanup --confirm-organized`, the task has no open held command, open decision or actionable `pub-*` receipt, in normal, legacy and cross-repo tasks. The audit fields exist, and the receipt files are byte-identical. Another task's items, a claimed or queued command of the same task, and `result-*` and `cont-*` receipts are unchanged. A replay changes nothing.
- AC6. A group that reproduces B1 (synthetic data) gives blockers that all have a decision. After the user accepts them the plan is clean, every settled Worker is archived, the group is closed and the run reaches `done` in one confirmation.
- AC7. The same items on a task that is not settled, a non-held command, a `result-*` or `cont-*` receipt, a task with an unfinished convergence and an unmerged or dirty worktree block exactly as before. Accepting only some items of a Worker keeps `worker_reached`.
- AC8. All suites named in the completion evidence pass, and no existing test is weakened. A changed expectation must follow from a locked decision and be named in the plan.

## Behavior map

| Behavior | Kind | Input and output | Owner | Coverage |
| --- | --- | --- | --- | --- |
| Run count below the last ordinal | changed | Thread read: rejected before, valid now | `retirement/evidence.py` | AC1, AC2 |
| Lost message found by absolute count | retained where it can prove something | `runCount` above the last ordinal: `lost_message` | `retirement/facts.py`, `sidebar/archive.py` | existing tests, AC2 |
| Listing per environment | changed | `*` before, projects now with `*` as fallback | `retirement/evidence.py`, `facts.py` | AC3 |
| Equal totals of all pages | retired on purpose | Only a complete chain and agreeing rows count | `retirement/evidence.py` | AC4 |
| Settlement closes leftovers | new for normal and legacy tasks, extended for cross-repo tasks | `settle-cleanup --confirm-organized` | `communication/`, `crossrepo/guard.py` | AC5 |
| Decision for settled-task leftovers | changed | `decisions: []` or a cascading `retain` before, one decision now | `retirement/preflight.py`, `plan.py` | AC6, AC7 |
| Archive predicate for accepted leftovers | changed only inside a confirmed retirement | `archive_unproven` before | `retirement/phases.py` | AC6, AC7 |
| Blockers of unsettled tasks | retained | unchanged | `retirement/preflight.py` | AC7, existing tests |

## Open questions

None for the user. Design choices to settle in the design: the stored form of a superseded command and publication receipt, the owner of the shared "settled-task leftover" rule, and the handling of B3, B10 and B12.
