# Implementation Plan: Cross-Repo Coordinator Discovery, Handoff and Fallback Dispatch

Read `prd.md` first, then `design.md`. The design is the contract. If the code or the host contradicts it, stop and report. Do not adapt silently. Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

## Status

- **Design review.** Closed by user decision after round 5. The last fixes had no independent review: D13 (pending question superseded at settlement), D19 (completed marked run as proof), D21 (delivery IDs from the complete target block) and D22 (link after eligibility). Write and run their guard tests before the code that depends on them.
- **Behavior change.** An autonomous `task.launch` is refused in every transport mode except `local-v2`, also for tasks inside one repository.
- **Size.** The estimate is 930 to 960 production lines, above the target of 600 to 800. Count them after step 5. Above 960, apply the cuts of design section 3 in their order and report them.
- **Live host check.** Part 2 of step 9 creates disposable threads. It needs the user's permission through `decision.required`. Without it, use the fallback named there. No other step creates a thread.

## Ground rules

- Python 3 standard library, Bash 3.2 and core Perl only. Run Python with `python3`. No new dependency.
- Each new file stays below 500 lines. `communication/group_commands.py`, `communication/group_receipts.py` and `communication/group_cli.py` get only calls into `crossrepo/guard.py` and options. Do not refactor them.
- `crossrepo` never calls T3 and writes no file. Existing modules import only `crossrepo.guard`, inside the hook.
- `scripts/t3-handoff.sh`, `scripts/t3-handoff-thread.sh`, all schemas and record versions stay unchanged.
- Tests use temporary Git repositories, linked worktrees, a local bare remote and temporary state directories. They never read or change real group records, sessions or threads. Concurrency tests use real processes and barriers, never sleeps.
- Existing assertions stay unchanged. If an existing test fails, fix the code.
- Red writes business tests through the public CLIs: `tests/test_cross_repo.py` and `tests/test_cross_repo_groups.py`. Blue writes the implementation and its own unit tests in `tests/test_cross_repo_unit.py`. Shared fixtures live in `tests/cross_repo_support.py` and are frozen with the contract.

## Steps

### Step 1. Red contract tests
- [ ] `tests/test_cross_repo.py`: AC1 to AC8 and the session part of AC10.
- [ ] `tests/test_cross_repo_groups.py`: AC9, the `submit` part of AC10, and the table of every writer against every task state (design section 13).
- [ ] Extend `tests/test_install.py` for R7.2.
- [ ] Add the host fixture described under D9 below, with sample IDs, titles and paths.
- **Check:** new tests fail because the behavior is missing, not because of setup errors. All existing suites pass on unmodified code.

### Step 2. Resolution and discovery (read-only)
- [ ] `crossrepo/host.py`, `crossrepo/discovery.py`, and the `resolve` and `discover` commands of `scripts/t3-cross-repo.py`.
- **Check:** AC1 to AC5. Real group stores with every kind of damage. No file changes during a read.

### Step 3. Session check
- [ ] `crossrepo/guard.py`: session check and pending item (design section 9).
- **Check:** sessions written by the real `scripts/t3-autonomous-state.sh`, and its `queue-pending` accepts the item.

### Step 4. Handoff and new coordinator
- [ ] `crossrepo/payload.py`: the three target forms.
- [ ] `crossrepo/routes.py` and the commands `handoff`, `default-branch` and `launch`.
- **Check:** AC6, AC7, AC8, the D21 and D22 guard tests, and the refusals of AC10 for these routes.

### Step 5. Direct dispatch
- [ ] `crossrepo/guard.py`: target shape, `frozen_target`, `is_live`, binding and marker proof.
- [ ] `dispatch`, `worker-launch` and `worker-send`.
- [ ] Hooks in this order: `submit`, `complete`, `set_remote_task_state`, `freeze_cleanup_intent`, `settle_cleanup`, `notify`. Run `tests/test_groups.py` after each one.
- **Check:** AC9, the rest of AC10, the state table, and the guard tests for D3, D8, D13, D14, D15, D18 and D19. Then count the production lines.

### Step 6. Stop guard and retirement
- [ ] The D24 check. If it fails, stop and report before any change to `policy/stop_guard.py`.
- [ ] The hook in `retirement/facts.py`.
- **Check:** settled and unsettled declared Workers, and an unchanged result for an undeclared local `remote-legacy` Worker.

### Step 7. Package and document
- [ ] Short sections in `skills/t3-branch-coordinator/SKILL.md` and `skills/t3-branch-dispatcher/SKILL.md`. Details in `references/cross-repo.md`.
- [ ] `scripts/install-skills.sh`, `tests/test_install.py`, and plugin version 1.10.0 in `.codex-plugin/plugin.json`.
- [ ] Root `README.md` and `README_CN.md`, both plugin READMEs, `references/sidebar.md` and `docs/agent-architecture.md`. English and Chinese stay in step.
- **Check:** install, `--check` and `--uninstall` with a temporary `--target`.

### Step 8. Regression
- [ ] Run every suite in the repository `CLAUDE.md` on the final HEAD (AC11).

### Step 9. Host checks before release
- [ ] Part 1, read-only: bind a fixture made from a real `t3_thread_read` of an existing agent-launched Worker (D9).
- [ ] Part 2, with the user's permission: the D23 scenario with disposable threads. Check a linked environment only if one is available.
- **Fallback:** without part 2, or where it fails, nobody repeats a Worker call. The same-Dispatcher rows of design section 11 follow the row for another Dispatcher. Change the guard test and `references/cross-repo.md` with it, and report D23 as not proven.

Steps 2 to 4 do not touch group code. Steps 5 and 6 ship together.

## Acceptance mapping

| Criterion | Red business tests | Blue unit tests | Step |
| --- | --- | --- | --- |
| AC1 | `test_cross_repo`: 0, 1 and 2 groups, closed, settled, archived, deleted | Eligibility of one lead | 2 |
| AC2 | `test_cross_repo`: branch, stream, empty stream, case | Slot filter | 2 |
| AC3 | `test_cross_repo`: every excluded role, `mcp:launch:` lead | Role precedence | 2 |
| AC4 | `test_cross_repo`: every damage and incomplete evidence | Page chain and field checks | 2 |
| AC5 | `test_cross_repo`: each signal | Match order | 2 |
| AC6 | `test_cross_repo`: exact call, repeat, changed target, `named` form | Digests and rendering | 4 |
| AC7 | `test_cross_repo`: bare remote with each evidence case | Probe result table | 4 |
| AC8 | `test_cross_repo`: exact arguments, occupied slot, unshown group | Model arguments | 4 |
| AC9 | `test_cross_repo_groups`: full lifecycle, refusals, rotation, crash points | `is_live`, `frozen_target`, marker proof | 5, 6 |
| AC10 | Both files: three routes and `submit` | Session file checks | 3, 4, 5 |
| AC11 | All existing suites, `test_install` | None | 7, 8 |

The required cases of each criterion are listed in design section 13. All of them are in scope.

**Affected existing behavior:** `group submit`, `complete`, `notify`, `remote-state`, `task-state`, `freeze-cleanup` and `settle-cleanup` for declared tasks, autonomous `task.launch` in three modes, and coordinator cleanup of a local `remote-legacy` Worker. Smallest useful check while working: `test_groups.py`, `test_flow.py`, `test_reconcile.py`, `test_transport.py`, `test_sidebar*.py`, `test_retirement*.py`, `test_stop_guard.py`, `test_install.py`, `scripts/test-t3-autonomous-state.sh` and the new files. Run the full list at step 8.

## Reviewed implementation checks

Copied from the review ledger. Do not edit these rows.

- [ ] D23 [BLOCKER] {"entrypoint":"Invoke the saved hostCall from t3-cross-repo.py handoff, launch, worker-launch and worker-send through the supported t3_thread_send or t3_thread_launch interface.","expected":"Host evidence shows one launched thread or one queued message per logical request. Where a result is inconclusive, the workflow keeps the original operation open and issues no replacement ID.","invariant":"I-13 and I-15 require an exact retry of an accepted operation to preserve one logical host effect.","scenario":"Accept the first call, withhold its reply from the calling workflow, then retry with the identical arguments and clientRequestId. Rotate the Dispatcher before retrying Worker operations and include a linked destination for those operations."}
- [ ] D24 [SHOULD_FIX] {"entrypoint":"python3 -m unittest plugins/t3-workflow/tests/test_cross_repo_groups.py (invoking communication.group_receipts.freeze_cleanup_intent on Repo A and policy.stop_guard.handle_prompt_bind + handle_stop on Repo B)","expected":"Both handle_prompt_bind and handle_stop return {} (allow stop with no decision='block'/'continue'), and Repo B's hook-state directory contains no session binding file for that sessionId.","invariant":"I-7 and Section 10: Repo A's dispatchRenderVersion 2 cleanup bind header sent to a Repo B Worker must never block Repo B's Stop Hook or write hook session state into Repo B.","scenario":"Freeze cleanupIntent in Repo A for a bound local cross-repo task to obtain authorizedMessage carrying [t3-bind:cleanup:<groupA>:...], then feed that prompt and a stop payload into handle_prompt_bind and handle_stop for a Repo B worktree whose Repo B has its own active Project Group."}
- [ ] D3 [SHOULD_FIX] {"entrypoint":"t3-flow.py group remote-state and group task-state, followed by t3-flow.py group complete --status rejected","expected":"The binding with --status queued is refused. With an allowed status, rejecting the command leaves the task open, and group close without --force is refused until task.settle finishes.","invariant":"I-6: a bound cross-repo Worker's task closes only through task.settle and the remote cleanup settlement.","scenario":"Submit and claim a declared remote-legacy launch, bind its Worker with valid read evidence and --status queued, then reject the launch command."}
- [ ] D9 [BLOCKER] {"entrypoint":"t3-flow.py group remote-state --worker-read with a saved t3_thread_read of a Worker that the Dispatcher launched through t3_thread_launch","expected":"The real read and the attributed fixture bind. The quoted marker and the later message are refused. The saved pages pass retirement.messages.parse with whole=true and contain the thread, project and worktree fields that the binding check needs.","invariant":"A Worker that was launched from the frozen call of a command can be bound, and a thread without the exact marker of that command cannot (I-5).","scenario":"Launch a disposable Worker from an agent thread with the marker as the first line of the message. Save its message pages and pass them to remote-state. Repeat with a fixture whose stored text has a host attribution line before the marker, and with one where the marker appears only inside a sentence or in a later message."}

Notes on these checks:

- **D9.** A read-only look at one existing Worker on 2026-12-26 showed that the host stores the sent text without an added line. The first message had `type: user_message`, `createdBy: agent`, `creationSource: mcp`, the launching thread as `senderThreadId`, a `runId` and `position: 0`. The thread had `projectId`, `worktreePath` and `link`, and `recentRuns` had `runId` and `status`. Keep the attributed fixture as well.
- **D9, paging.** `retirement.messages.parse` accepts only pages from the newest to the oldest. Read back with `beforePosition` until `earlierPosition` is null. A read with `afterPosition` has another shape and is refused.
- **D23.** The design sends no Worker call from a second Dispatcher, so its rotation part must show that no call is given. The rest needs step 9 part 2.

## Guard tests for recurring design classes

- [ ] I-11 (D1): tests/test_cross_repo.py: the new form for the default slot and a named stream names no group or lead, and the intake rule covers all three target forms
- [ ] I-12 (D2): tests/test_cross_repo.py: sessions enabled by the real script with no coordinator and with --coordinator default
- [ ] I-6 (D3): tests/test_cross_repo_groups.py: settlement from awaiting_remote_recheck, then archive and retirement checks
- [ ] I-2 (D4): tests/test_cross_repo.py: missing group status, malformed relationshipToParent, foreign project and malformed environment links never give none, one or many
- [ ] I-2 (D5): tests/test_cross_repo.py: a broken unrelated project is only listed under unchecked, the same defect in the requested project is an error
- [ ] I-11 (D6): tests/test_cross_repo.py: an occupied slot with a live and with an inactive lead gives slot_occupied without a call and without a takeover hint
- [ ] I-5 (D8): tests/test_cross_repo_groups.py: a launch object with project, environment or workspace fields is refused, and the host call takes its destination only from crossRepo
- [ ] I-1 (D11): tests/test_cross_repo.py: a shown group on another slot does not block a launch, a new unshown group gives groups_changed without a call
- [ ] I-13 (D12): tests/test_cross_repo.py: a saved launch call stays valid after bootstrap and after a changed HANDOFF role
- [ ] I-14 (D13): tests/test_cross_repo_groups.py: notify without acknowledgement, settlement, then pending-deliveries has no call for the question
- [ ] I-8 (D14): tests/test_cross_repo_groups.py: autonomous and standing task.launch are refused in every transport mode except local-v2, and an identical replay still returns
- [ ] I-13 (D15): tests/test_cross_repo_groups.py: identical worker-launch output for one envelope, no address or placeholder in the message, environmentId only for a linked Worker
- [ ] I-15 (D18): tests/test_cross_repo_groups.py: no call for a second Dispatcher, crash between binding and completion, failed retry after an unclear first call
- [ ] I-16 (D19): tests/test_cross_repo_groups.py: complete and freeze-cleanup with a marked message without a run and with a queued, running, cancelled, failed and completed run
- [ ] I-13 (D21): tests/test_cross_repo.py: close and bootstrap again under the same lead gives a distinct identity, and an unchanged route gives the same call
- [ ] I-4 (D22): tests/test_cross_repo.py: takeover that kept the old leadLink, and a settled lead without a link beside a healthy candidate

Earlier rounds asked for more cases of the same classes. They are part of design section 13 and are required too:

- [ ] I-12 (D2): contradictory, wrongly scoped, linked and boolean-version session files, and a session created under `umask 022`.
- [ ] I-6 (D3): every status transition of a declared task through `remote-state` and `task-state`, including `queued`, closed statuses and updates after settlement.
- [ ] I-14 (D13): two competing `task.resolve` commands with a rotation, settlement before the send intent of a choice and the reverse order, and a first question after cleanup has started.
