# Implementation Plan: `/t3-coordinator-cleanup`

Read `prd.md` first, then `design.md`. The design is the contract. If the code or the host contradicts it, stop and report. Do not adapt silently. Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

## Status and approvals

- **Design review.** Closed by user decision after round 6. The last fixes (D6, D8 and D15 in design sections 9 and 11) had no independent review. Write and run their guard tests before the code that depends on them.
- **D7.** The finding about a sidebar tidy that archives a Worker early was rejected with evidence, and round 6 confirmed this. The accepted behavior still has a guard test.

Approving this plan approves these points:

1. **Host gate.** Step 1 must prove that T3 shows a human wrote the confirmation. If it cannot, implementation stops and the user decides.
2. **Two additions to existing commands.** `archive-worker` can return the reason `archive_deferred`, only for an open `task.settle` that this skill submitted. `group close` gets the optional flag `--expect-record`. Existing calls behave as before.
3. **Remote Workers are never cleaned by this skill.** They need a verified cleanup first, or are retained.
4. **Known limits.** T3 cannot check and archive in one step. A message that arrives in between is detected, the thread is restored, and the message must be sent again. For the Coordinator's own archive nothing can check afterwards.
5. **Live checks.** Step 1 and step 10 create short-lived disposable threads, one temporary Project Group and temporary worktrees, and remove or archive only those. They touch no other thread.

## Ground rules

- Python 3 standard library only. Run Python with `python3`. No new dependency.
- Each `retirement/` file stays below 500 lines. `communication/groups.py` (599 lines) and `communication/group_cli.py` (502 lines) are already above the limit. Add only the digest function, its check and the flag there. Do not refactor them.
- `t3-flow.py` never imports `retirement`. Only the CLI `scripts/t3-coordinator-cleanup.py` does.
- Tests use temporary Git repositories, temporary settings directories and the in-memory host of `tests/sidebar_support.py`. They never read or change real group records, sessions or threads.
- Concurrency tests use real processes and barriers, never sleeps.
- `test_groups.py`, `test_flow.py`, `test_reconcile.py` and the sidebar suites keep their assertions. If one fails, fix the code.
- Red writes business tests through the public CLIs (`tests/test_retirement_flow.py`). Blue writes the implementation and unit tests (`tests/test_retirement_unit.py`). Both share `tests/retirement_support.py`, which is frozen with the contract.

## Steps

### Step 1. Capture host contracts
- [ ] Verify each item of design section 16 step 1 with disposable threads. Include the message field that shows human origin, message reads during the current run, `clientRequestId` deduplication, the terminal state of an interrupted run, and self-calls without a thread ID.
- [ ] Save the observed shapes, without private titles, links or paths, as `tests/fixtures/` files for the in-memory host.
- [ ] Archive the disposable threads.
- **Stop:** if human origin cannot be proven, or another fact is false, report it and return to planning. Do not start step 6.

### Step 2. Red contract tests
- [ ] `tests/test_retirement_flow.py`: AC1 to AC10 through the public CLI, the guard tests below, and the cases of the design section 15 list that need several commands.
- [ ] Extend `tests/test_install.py` for AC11.
- **Check:** new tests fail because the behavior is missing, not because of setup errors. All existing suites pass on unmodified code.

### Step 3. Shared helpers
- [ ] `sidebar/archive.py`: role-neutral state check extracted from `read_failures`. `sidebar/layout.py`: builder for self-calls. Separate commit without behavior change.
- [ ] `communication/drift.py` and `sidebar/records.py`: optional skip set for tasks with a missing or foreign worktree, including the breaker path in `policy/stop_debt.py`.
- [ ] `scripts/t3-sidebar.py`: `archive_deferred` for an open command with `archiveBy: "lead"`.
- [ ] `communication/groups.py` and `communication/group_cli.py`: record digest over the group record and the flow record of every `local-v2` task, checked under the existing locks before any write, and the flag `--expect-record`.
- **Check:** sidebar, drift, groups, flow, reconcile and Autonomous suites, plus the D17 rows, the I-6 close tests and the first part of the D7 row.

### Step 4. Scope, evidence and Git facts (read-only)
- [ ] `retirement/scope.py`: identity, owned set, Dispatcher proof, competing claims (AC1, AC2).
- [ ] `retirement/evidence.py` and the `scope` and `collect` commands: requests, freshness, sessions, receipts (AC4).
- [ ] `retirement/gitfacts.py`: path classes, tree state, child inventory, stage gate, merge proof, input digest from one snapshot, and the `check-inputs` command.
- **Check:** real Git repositories for merge commit, squash, rebase, revert and an indentation-only difference. No file, lock or index changes during a read.

### Step 5. Preflight and plan (read-only)
- [ ] `retirement/preflight.py` and `retirement/plan.py`: blocker catalog, acceptance rules, lanes, ordered actions, plan digest, allowed changes (AC3, AC6, AC7, AC10).
- **Check:** every blocker code alone and all combined, for an active group, a closed group and a version 1 record. Each code has a way out (I-13).

### Step 6. Ledger and confirmation
- [ ] `retirement/ledger.py` and the `confirm` and `status` commands: private file, lock, revision, user-message proof.
- **Check:** damage, symlink, revision conflict, agent-written or scheduled reply, stale plan, and a confirmation in a later Coordinator run.

### Step 7. Phase A: Workers
- [ ] `retirement/execute.py`: grouped lane, then archive only.
- [ ] `retirement/direct.py`: direct lane.
- [ ] `skills/t3-task-cleanup/SKILL.md`: `check-inputs` before the first deletion when a digest is given, the limit to the compared manifest, and the direct-lane receipt.
- **Check:** the I-3, I-14 and I-15 guard tests, the D5 and D7 rows, both races around archive (AC9), and a stop after every single step (AC8).

### Step 8. Phases B to D
- [ ] `retirement/execute.py`: schedules, sessions, close with `--expect-record`, Dispatchers, summary, unpin, self-archive.
- **Check:** each phase refused when requested early (AC5), the I-6 guard tests, a refused close that is planned again, and no action after self-archive. Split `execute.py` by phase if it comes close to 500 lines.

### Step 9. Package and document
- [ ] `skills/t3-coordinator-cleanup/SKILL.md` (short), `references/coordinator-cleanup.md` (contract), the pointer in `skills/t3-branch-coordinator/SKILL.md`, and `references/sidebar.md`.
- [ ] `scripts/install-skills.sh` and `tests/test_install.py`.
- [ ] Root `README.md` and `README_CN.md`, both plugin READMEs, and `.codex-plugin/plugin.json`. English and Chinese stay in step.
- **Check:** install, `--check` and `--uninstall` with a temporary `--target`.

### Step 10. Final verification
- [ ] Run every suite in the repository `CLAUDE.md` on the final HEAD.
- [ ] Retire one disposable Coordinator with one grouped and one direct Worker in T3. Check that nothing outside this unit changed.
- [ ] Record any check that could not be run, and why.

Steps 3 to 6 can be reviewed as a change that performs no cleanup. Ship steps 7 to 9 together.

## Acceptance mapping

| Criterion | Red business tests (`test_retirement_flow.py`) | Blue unit tests (`test_retirement_unit.py`) | Step |
| --- | --- | --- | --- |
| AC1 | `scope` from each wrong role, an unknown thread and a folder outside Git | Role conflicts, host identity mismatch | 4 |
| AC2 | Two Coordinators in one repository, shared Worker and Dispatcher | Competing claims, Dispatcher proof, reused slots | 4 |
| AC3 | Every blocker of Locked Decision 2 alone, then all | Every catalog code and its decision | 5 |
| AC4 | Missing and malformed host, Git and PR evidence | Freshness, duplicates, contradictions per source | 4 |
| AC5 | Ordered plan, early phase requests | Phase gates with an altered ledger | 5, 7, 8 |
| AC6 | Changed record, run, thread, commit and file after `confirm` | Allowed-change comparison | 5, 7 |
| AC7 | Archived Worker and Dispatcher cause no call | Leftover and unknown-cleanup rules | 5, 7, 8 |
| AC8 | Interruption before, after and between every step | Refused and unanswered call rules | 7, 8 |
| AC9 | Message during Worker and Dispatcher archive | `lost_message` and run counts | 7, 8 |
| AC10 | Version 1, closed group, remote Worker, squash merge | Merge proof and lanes | 4, 5, 7 |
| AC11 | `test_install.py` and all suites | None | 9, 10 |

**Affected existing behavior:** Worker archive and tidy, drift and open-work reading, `group close`, and `$t3-task-cleanup`. Smallest useful check while working: `test_sidebar*.py`, `test_drift.py`, `test_groups.py`, `test_flow.py`, `test_reconcile.py`, `test_stop_guard.py`, `test_install.py` and the two new files. Run the full list at step 10.

## Guard tests for recurring design classes

- [ ] I-6 (D6): test_retirement_flow: forced close with an accepted open local-v2 task whose stage or run changed after the read leaves the group active with bind key and outbox
- [ ] I-14 (D7): test_retirement_flow: archive_deferred while the command is open; a tidy archive after it is accepted with unchanged HEAD and halts with changed HEAD
- [ ] I-15 (D8): test_retirement_flow: a file created between comparison and submit, and a build output known only from the thread, stay in place in both lanes; other input changes after submit delete nothing
- [ ] I-6 (D11): test_retirement_unit: archived stateless Worker without receipt blocks until retained and causes no archive call
- [ ] I-5 (D12): test_retirement_flow: two concurrent next calls issue one action; an unchanged target halts in the issuing run and is reissued once only after that run is terminal
- [ ] I-3 (D15): test_retirement_flow: a direct Worker with a removed child worktree reaches archive under one confirmation; a second run or an unlisted change voids it
- [ ] I-3 (D17): test_retirement_flow: missing and foreign path with a Worker breaker marker cause no Git command at that path, receipts and outbox still reported
- [ ] I-12 (D20): test_retirement_flow: a Worker with two active tasks is cleaned twice and archived once with the latest cleanup run; mixed lanes block in preflight

Earlier rounds asked for more cases of the same classes. They are part of the design section 15 list and are required too:

- [ ] I-6 (D6): a decision, a milestone and a reopened legacy task between the last read and the close, with and without `--force`.
- [ ] I-15 (D8): a moved HEAD, a changed child checkout and a new `replaySlots` entry after submit.
- [ ] I-6 (D11): an active build output blocks. A closed pre-existing simulator and a retained worktree do not.
- [ ] I-3 (D15): two finished `local-direct-legacy` Workers finish under one confirmation.
- [ ] I-14 (D7): a refused archive stays final across later runs.

## Implementation checks from the review ledger

These rows are copied unchanged. The first and third D17 rows cover a foreign path. The second also covers a missing one, as the final design requires.

- [ ] D17 [SHOULD_FIX] {"entrypoint":"plugins/t3-workflow/sidebar/records.py:open_work and plugins/t3-workflow/communication/drift.py:compute_group_drift via `python3 -B -m unittest discover -s plugins/t3-workflow/tests`","expected":"Zero `subprocess.run` calls reference the foreign worktree path; `open_work` returns both `unconsumed_publication_receipt` and `unacked_outbox_lead`; calling `open_work` without the skip set preserves existing behavior.","invariant":"Calling `records.open_work` or `drift.compute_group_drift` with a task in the skip-worktree set executes zero Git or workflow-state reads in that task's worktree—even when a worker Stop-breaker marker exists—while still reporting all group outbox drift and actionable task receipts.","scenario":"Create an active group with a local-v2 task whose recorded `worktreePath` points to a separate foreign Git repository, seed an unconsumed `pub-*` receipt, a pending lead outbox item, and a `drift-<gid>-worker-*.json` Stop-breaker marker for that task, then call `records.open_work` with that task in the skip-worktree set while intercepting `subprocess.run`."}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"scripts/t3-coordinator-cleanup.py preflight through sidebar.records.open_work, with the existing sidebar open_work caller exercised as the compatibility control","expected":"The path blocker, actionable receipt and milestone all appear. The observed Git and workflow-state reads contain no rejected checkout. No mutation is returned, and ordinary sidebar behavior is preserved.","invariant":"Preflight can classify owned records, receipts and outbox entries without opening or running Git in a rejected checkout, including through Worker debt evaluation.","scenario":"Create an active local-v2 task that names an existing checkout in a different repository. Add its Worker breaker marker, a valid actionable publication receipt and a pending group milestone. Repeat with a missing checkout."}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"scripts/t3-coordinator-cleanup.py preflight, through sidebar.records.open_work","expected":"The result contains worktree_foreign and the unconsumed receipt, and the recorded subprocess calls contain no command that targets the foreign path.","invariant":"A task whose recorded worktree is foreign causes no Git or workflow-state read at that path, and all its records and receipts are still reported.","scenario":"An active local-v2 task records a worktree in another repository, has an unconsumed publication receipt, and has a hook-state Worker breaker marker whose debt keys match a live debt."}
- [ ] D5 [SHOULD_FIX] {"entrypoint":"scripts/t3-coordinator-cleanup.py confirm and next, with the returned arguments executed through scripts/t3-flow.py group submit and group complete","expected":"The second confirmation returns a different command ID, and submit creates a new queued command with a pending wake. The crash replay returns the original ID and creates no second command.","invariant":"Replays within one confirmation reuse one command ID. A new confirmation after a rejected task.settle issues a new command ID and wakes the Dispatcher.","scenario":"Confirm a plan, submit its task.settle, complete it as rejected before freeze-cleanup, restore the same clean facts, run preflight and confirm again, then call next. Separately, repeat next after a crash within one confirmation."}
- [ ] D7 [BLOCKER] {"entrypoint":"plugins/t3-workflow/scripts/t3-sidebar.py archive-worker and plugins/t3-workflow/scripts/t3-coordinator-cleanup.py next via `python3 -B -m unittest discover -s plugins/t3-workflow/tests`","expected":"(1) Open `task.settle` returns `calls: []` with `archive_deferred`, and completed `task.settle` returns the normal `archive` call; (2) `next --result refused` stores `refused` and halts, and the later run also halts with zero archive calls; (3) the crash recovery run with no recorded answer reissues the archive call once.","invariant":"`t3-sidebar.py archive-worker` returns `archive_deferred` while `task.settle` with `archiveBy: 'lead'` is open and allows `tidy`/`archive-worker` once `task.settle` is terminal; a Coordinator archive refusal recorded via `next --result refused` is final across later runs under the same confirmation, whereas an interrupted call without an answer reissues once after the issuing run is terminal.","scenario":"(1) Run `t3-sidebar.py archive-worker` on a settled `task.settle` with `archiveBy: 'lead'` before and after `group complete`; (2) issue Coordinator archive via `next`, call `next --result refused` with unchanged host state, then invoke `next` again from a new Coordinator run; (3) separately crash after issuing archive without calling `--result`, mark the issuing run terminal, and invoke `next` from a new Coordinator run."}

## Rollback

Follow design section 14. Before a rollback, check `status` for an active run. The shared helpers of step 3 are inert without this skill, so removing the skill, CLI and package is enough to stop using it.
