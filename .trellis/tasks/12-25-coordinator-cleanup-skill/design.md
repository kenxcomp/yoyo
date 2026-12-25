# Design: `/t3-coordinator-cleanup`

Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

## 1. Summary

Add a `retirement/` package and a thin CLI. The CLI proves ownership from records of the current repository, evaluates the whole unit, and then returns **one action at a time**. It never mutates T3, Git or workflow records.

- The Dispatcher keeps grouped cleanup and settlement.
- `t3-flow.py` keeps group closure.
- `t3-autonomous-state.sh` keeps session changes.
- The skill collects host evidence, talks to the user and executes the returned action.

A private ledger stores only the confirmation, acceptances and crash-recovery facts that exist nowhere else.

## 2. Invariants

- **I-1 Ownership.** An owned thread has a readable proof in this repository. Titles, parents, listings and sidebar groups are never proof.
- **I-2 Single writer.** `retirement/` never writes group, flow, receipt, workflow-state or session records.
- **I-3 Admission.** No mutation is returned without a valid confirmation and fresh evidence for the complete unit. `next` is the only place that compares the unit with the confirmation. The two actors that act later than `next`, the cleaning Worker and `group close`, each check one value that `next` computed (section 11).
- **I-4 One mutation.** At most one mutation is outstanding. Its intent, `before` facts and issuing Coordinator run are stored before it is returned.
- **I-5 Uncertainty.** An uncertain step is reconciled before any retry. If the result stays unknown, the run halts.
- **I-6 Phase order.** A later phase needs proof of the earlier phase from records and fresh reads. A ledger flag alone is never enough.
- **I-7 Preserved resources.** No path removes a Worker's own worktree, its task branch, a dirty tree or the main checkout.
- **I-8 Unproven IDs.** A carried-over ID without proof causes no host read, blocker, cleanup or archive. It is only listed.
- **I-9 Lost messages.** A Worker with more runs than its cleanup run is never archived, whether or not the host shows it as archived.
- **I-10 Abandoned commands.** An accepted open command is never left in a group whose Dispatcher this plan will wake.
- **I-11 Last call.** The Coordinator's archive is the final call. Nothing after it is needed.
- **I-12 Predicted archive.** Every planned Worker archive passes the existing record predicate in preflight, except for reasons that the planned cleanup itself clears.
- **I-13 Way out.** Every blocker code names an executable next step or an allowed decision for each record state: active group, closed group and version 1.
- **I-14 One archive owner.** While a retirement `task.settle` is open, only the Coordinator may archive its Worker. When the command ends, the ordinary archive rules apply again.
- **I-15 Same inputs.** A Worker deletes nothing for this skill unless its cleanup inputs are the ones that `next` just compared. After that, `$t3-task-cleanup` applies all of its own file, HEAD, registration and exclusivity checks. This skill never widens or replaces them.

## 3. Modules

| Module | Responsibility |
| --- | --- |
| `retirement/scope.py` | Identity, owned set with proof, competing claims, unproven IDs |
| `retirement/evidence.py` | Evidence requests, optional collection, strict loading, freshness, sessions and receipts |
| `retirement/gitfacts.py` | Path validation, tree state, stage gate, merge proof, cleanup input digest |
| `retirement/preflight.py` | Blocker catalog and `clean`, `blocked` or `refused` |
| `retirement/plan.py` | Lanes, ordered actions, digest, allowed-change comparison |
| `retirement/direct.py` | Marked cleanup message and receipt for Workers that no Dispatcher can clean |
| `retirement/ledger.py` | Private file, lock and revision |
| `retirement/execute.py` | Phase gates, next action, reconciliation and summary data |
| `scripts/t3-coordinator-cleanup.py` | Arguments and JSON output only |

Dependencies run `scripts -> retirement -> sidebar, autonomous_audit, communication`. No reverse import is allowed, and `t3-flow.py` must not import `retirement`. Keep each file below 500 lines.

### Small changes to shared code

- `sidebar/archive.py`: extract a public, role-neutral state check from `read_failures`, taking the thread, run ID and expected worktree. Existing outputs stay identical.
- `sidebar/layout.py`: add a builder for self-calls without a thread ID, beside `settle_self`.
- `communication/drift.py` and `sidebar/records.py`: the drift readers and `open_work` get an optional set of tasks whose worktree must not be read. For such a task, the direct Git and workflow-state reads are skipped. So is the check of Worker breaker markers, because `policy/stop_debt.py` runs Git at the same path without checking that it exists, and its result is only advisory. All records, outbox entries and receipts are still classified, and a receipt that needs the skipped facts stays actionable. Without the argument, results are the same as before.
- `scripts/t3-sidebar.py`: `archive-worker` returns no call and the reason `archive_deferred` while the task's `task.settle` command is open and its frozen payload has `archiveBy: "lead"`. `Repository.envelopes` holds only open commands, so the rule ends with the command and tidy works as before.
- `communication/groups.py` and `communication/group_cli.py`: `group close` gets the optional flag `--expect-record DIGEST` (section 11, phase B). A call without the flag behaves exactly as today.

`autonomous_audit/sessions.py` stays unchanged. It treats a symlink as an absent file and reads the sessions of every Coordinator, so it does not fit an ownership check.

## 4. CLI contract

| Command | Effect |
| --- | --- |
| `scope --thread T` | Owned set or refusal, plus the exact evidence requests |
| `collect --thread T --dir D` | Optional. Runs allowlisted local reads: `t3 thread show`, `t3 thread list`, `gh pr view` |
| `preflight --thread T --evidence D [--accept CODE:SUBJECT]...` | Verdict, all blockers, Dry-Run and digest |
| `confirm --thread T --plan DIGEST --evidence D [--accept CODE:SUBJECT]...` | Rebuilds the plan, checks the user's reply and stores the confirmation |
| `next --thread T --evidence D [--result ok\|refused]` | Records what the host answered to the outstanding call, verifies the outstanding step, then returns one action, `wait`, `halt` or `done` |
| `status --thread T` | Stored phase, without host reads |
| `check-inputs --expect DIGEST` | Run by a Worker in its own worktree before it deletes anything. Read-only. Prints whether the cleanup inputs are unchanged |

Every command prints one JSON object and exits 0 for evidence problems. Wrong usage exits 2. There is no option to skip a check or accept everything.

Actions are either a T3 host call or an argument list for an existing Yoyo command. The skill renders the JSON in the user's language.

## 5. Identity and ownership

### Identity

1. Load the repository with `records.load_repository`.
2. Refuse outside Git, for an unknown thread, or when the thread is only a former lead, Dispatcher, Worker or orphan. Return an empty plan and no evidence requests.
3. Refuse when the invoking thread has conflicting roles.
4. Before `preflight` can be clean, `--thread` must equal the `currentThreadId` of a fresh host listing page.

An unreadable record in this repository gives a `blocked` result with zero actions once the role is known. If the role itself cannot be established, the result is `refused`.

### Owned set

| Record | Treatment |
| --- | --- |
| Group led by the current thread, active or closed | In scope |
| Bound task Worker or cleanup-intent Worker | In scope with its environment |
| Version 1 record with `coordinator == T` | Its `thread` is in scope through that exact record |
| `activeDispatcherThreadId` | In scope, also for a closed group |
| Retired Dispatcher from this group | In scope after the proof below |
| Carried-over Dispatcher or `historicalExcludedWorkers` entry | Listed as `unproven_carried_over`, otherwise ignored |
| Rejected launch that never bound a Worker | Listed, no action |
| Any other unbound task or version 1 record | `launch_unbound` blocker. `acknowledge` is allowed in a closed group and for version 1, because no command can reject such a record |
| Version 2 orphan that names an owned group | `orphan_record` blocker |

**Dispatcher proof.** Only `bind_dispatcher` appends to `retiredDispatchers`, and it increments `epoch` in the same transaction. The last `epoch - 1` entries were therefore retired in this group.

- Entry `i` of that suffix belongs to epoch `i`, starting at 1.
- It must match the `targetThreadId` of the `dispatcher.init` item with the same group and epoch.
- A mismatch, a missing or duplicate init item, or fewer than `epoch - 1` entries gives `record_contradiction`. The writer stores the retirement and the init item in one transaction and never removes outbox items, so a gap is damage and not carry-over.
- Entries before the suffix are carried over.

An ID that is also proven by another owned record uses the proven role.

### Competing claims

Check every owned `(environment, thread)` pair against all other local records. A claim by a group with another lead or by another version 1 Coordinator gives `shared_thread`.

`Index.conflicting` does not cover Worker and Dispatcher collisions, so `scope.py` checks those too. The orphan role is accepted only for the current Coordinator's own version 1 record.

A Worker used by several owned tasks is one subject. Every one of those tasks must be proven. Contradictory worktrees or environments block. A Worker with uncleaned tasks in both an active group and a closed group or version 1 record gives `mixed_cleanup_lanes`, because no single archive proof can cover both. Only `retain` is offered.

## 6. Evidence

The planner consumes saved files. `collect` makes common local reads less error-prone, but it is optional. MCP results cover linked machines, schedules, identity and hosts without the CLI.

- `scope` issues a random collection ID and start time.
- Each evidence file records that ID, its subject, environment, time and content hash.
- Missing, old, future-dated, duplicate, malformed or mismatched evidence gives `evidence_missing`, `evidence_stale` or `evidence_invalid`.
- A new collection is required for every `next` call.
- Unknown fields are ignored. Missing required fields block.

| Source | Required facts |
| --- | --- |
| Thread read | Archive, settled and run state, run count, requests, worktree and branch |
| Listing | Pin, waiting state, background tasks, sidebar group and parent thread. An archived thread may be absent |
| Worker messages | Requested only while a direct cleanup is outstanding: marker, sender, run ID and the final reply |
| Coordinator messages | Requested by `confirm`, and in phase D after the summary was issued: delivery of the summary and the user's next message |
| PR read | URL, repository, base, state and head SHA. The query uses the recorded URL if there is one, and otherwise the exact head branch and base |
| Scheduled tasks | ID, bound thread, project and enabled state |

Listings and message reads must be complete. Reuse the page rules of `sidebar/observations.py`. An incomplete listing or message read is `evidence_missing`.

From each listing, first take the live threads whose parent is the Coordinator. They only show whether the Coordinator is busy and never join the owned set. Then drop every row that is not owned.

### Local reads

Clear inherited `GIT_*` variables and disable optional Git locks. Do not fetch.

1. **Validate paths first.** Put each recorded local worktree into one of three classes.
   - **Valid:** it exists and is a registered worktree of this Git common directory.
   - **Missing:** nothing exists at the path. With cleanup proof this is `already-reclaimed`. Otherwise it is `worktree_missing`.
   - **Foreign:** it exists elsewhere or is a symlink. This is `worktree_foreign`.
2. **Check the tree** with NUL-delimited status, all untracked files and submodules included. Tracked changes and untracked files that Git does not ignore block. Ignored files, also in `.tmp/`, are listed in the Dry-Run and left to the file-by-file rules of task cleanup.
3. **List the child worktrees** that cleanup may remove, from `ownership.allDelegates[]` and `ownership.replaySlots[]` in the workflow state. Each one that still exists must be registered here and have the recorded branch and `headSha`. A difference gives `child_mismatch`. Tracked or unignored files give `child_dirty`. Ignored files are listed. An entry marked `retain` is shown as staying.
4. **Check the stage gate** with `check-stage-ready --for cleanup` only when both state and lock already exist as regular files. State without its lock gives `evidence_invalid`, so preflight creates nothing.
5. **Check receipts and work** with `records.open_work`, for active and closed groups. The drift reader runs Git in each recorded path, so name every task with a missing or foreign path as a task whose worktree must not be read. Their receipts are still checked, and the two classes keep their different results from step 1. For a closed group, also classify unconsumed sidecars with `classify_receipt_state`.
6. **Check sessions** by exact path, and never by scanning the project's sessions.
   - Each owned group: `autonomous_group_paths` in `communication/group_store.py`.
   - Version 1: the file for this Coordinator's key, and `sessions/default.json` only if its `coordinatorThreadId` is this thread.
   - Read them with `read_private_json`, so symlinks, wrong permissions and damage block. Another Coordinator's damaged session is not read. Never use `status` as proof for a closed group.

A schedule bound to the Coordinator but unknown to an owned session is also reported. This covers interrupted patrol registration, watchdogs and `--scope` sessions.

## 7. Merge proof

**Target.** Use `targetRef` of the group. For version 1, use `taskMeta.targetBranch` of the workflow state. A version 1 task without that state can only use step 3 below, and the Dry-Run shows the base of its PR. Otherwise report `target_unproven`. Never guess a branch.

For the current worktree tip `H`, check in this order:

1. An open PR for the recorded URL or the exact branch gives `pr_open`.
2. `H` is an ancestor of the local or remote-tracking target.
3. A PR of this repository with that branch and target is `MERGED`, and `H` equals its head SHA or is an ancestor of it. This covers squash and rebase merges of PRs.
4. For local-only work, one commit on the target after the merge base contains exactly the content of `H`: for every path that differs between the merge base and `H`, mode and blob are the same, and deleted paths are absent.
5. Otherwise report `merge_unproven`. Use `commits_after_merge` when `H` is ahead of the merged PR head.

Do not use `git cherry` or patch IDs as proof. Both ignore whitespace, so two Python changes that differ only in indentation match. A local check confirmed this.

Step 4 is exact but can miss a squash onto a target that changed the same files. That is a safe false blocker. Failed commands, missing objects and oversized probes are unknown state and block. No fetch is made.

A rejected or abandoned bound task uses the same rules. With no unique commits it passes step 2.

**Remote Workers.** Nothing on this machine can prove the current tip or files of a remote worktree. This skill therefore never starts a remote cleanup.

- With a Dispatcher-verified cleanup receipt and a settled intent, the Worker is archive only. A recorded PR must be merged.
- Without them, report `remote_cleanup_required`. The user can finish the task first with the normal `task.settle` flow, or retain the Worker.

## 8. Preflight decisions

All subjects are evaluated even if one fails. Each blocker has `code`, `subject`, `record`, `evidence`, `explanation`, `nextSteps` and `decision`.

**Planned work is not a blocker.** This includes a `completed` task that still needs cleanup. It also includes a bound `local-direct-legacy` task with any other non-terminal status, if its thread is idle, no recheck, other leftover, decision or other command is open, and the merge proof passes. No command records delivery for that mode, so only `task.settle` closes such a task. An unsettled cleanup intent whose command has ended without success is planned again under a new command ID. An open `local-v2` task stays a blocker.

| Decision | Applies to | Effect |
| --- | --- | --- |
| `fix-only` | Unreadable, contradictory or shared records. Foreign paths. Busy, queued or waiting threads. Bad evidence. Unbound launch, unconsumed receipt or drift in an active group. Unavailable Dispatcher. Unknown schedule | Fix and run preflight again |
| `retain` | Dirty or missing Worker worktree, child worktree problems, unmerged work, unproven target, open or closed-unmerged PR, unfinished stage state, remote cleanup, mixed lanes, lost message, archived Worker with a newer run, leftovers or unknown cleanup | Leave that idle Worker completely untouched and list it |
| `abandon-at-close` | Open command, task or decision of an active group | Close with a reason that names each item |
| `acknowledge` | Open items, unconsumed receipts and unbound launches that remain in a closed group. Unbound version 1 records | No action. The Dry-Run lists each one with the `closeReason` and says that an unrecorded thread may exist |
| `acknowledge` | Dirty Coordinator checkout, or unpushed commits in its dedicated worktree | Archive only the thread and leave the checkout untouched |
| `include` | Session or patrol owned by this unit | Delete and disable it in phase B |

### Acceptance rules

- Each acceptance is one `CODE:SUBJECT`, tied to the current facts and included in the plan digest.
- `retain` never applies to a running or pending thread.
- A bound Worker of an abandoned open task must also be retained.
- An open command or decision that reaches a planned Worker must be resolved, or that Worker must be retained too. Decide this in preflight with `record_failures`, ignoring only the reasons that the planned cleanup clears. This also applies to items left in closed groups. `archive_worker` is not weakened.
- An open command can be abandoned only when no grouped cleanup remains in that group. Otherwise the wake for `task.settle` could make the Dispatcher execute it. Resolve that command first.
- `--force` is used only for accepted open commands or tasks. An accepted decision needs a close reason but not force.
- Accepting an item never accepts another one that appears later.

### Additional checks

- If grouped cleanup is needed, the active Dispatcher must exist, be unarchived and have no pending request or background task. Otherwise report `dispatcher_unavailable`.
- The Coordinator's own active run is allowed. Requests, background tasks and live children block. A queued run blocks: `activeRunId` is set and `latestRunId` differs from it.
- An archived subject gets no archive call.
- **Lost message.** If `runCount` is greater than the ordinal of `latestRunId`, an archive cancelled a message. This gives `lost_message` for archived and unarchived Workers, also before a new cleanup run could hide it. A cleanup run without a readable ordinal is incomplete evidence. The next step is to unarchive if needed and send the message again.
- A Worker that did real work after its cleanup is cleaned again if `latestRunId` differs from the cleanup run and `runCount` equals its ordinal. If it is archived, report `archived_with_newer_run`.
- **Archived without cleanup proof.** Show `already-archived, cleanup not proven`. Check the whole ownership manifest of the workflow state: child worktrees, temporary branches, simulators and build outputs. Judge each entry by its intended end state:

  - A disposition of `retain` or `retained`, and a pre-existing simulator recorded as `closed`, is preserved on purpose. List it.
  - `cleaned` and `deleted` are done. If such a resource still exists, the entry is left over.
  - Any other disposition is left over unless the resource is proven to be gone.

  The Dry-Run says that simulator states are recorded values that were not checked.

  If the tree and merge checks pass and nothing is left over, no action follows. Otherwise report `archived_with_leftovers`: unarchive the Worker and run preflight again, or retain it.

  Without a workflow state there is no resource list, so nothing shows what is left. Report `archived_cleanup_unknown`. The Worker is still recorded as `already-archived` and never archived again, but the user must either unarchive it for a cleanup or retain it explicitly.

## 9. Dry-Run and confirmation

The Dry-Run shows:

1. Each thread with its verbatim link, role, branch, PR, worktree, status and merge proof.
2. Exact ordered actions, including any `ungroup` before a Worker archive.
3. Everything that stays: Worker worktrees and task branches, the Coordinator checkout, retained Workers and unproven IDs.
4. The limit that references in other repositories were not checked.

The digest covers ownership proofs, relevant facts, lanes, actions, acceptances and retained items. It excludes timestamps, titles, free disk space, and the Coordinator's own run IDs and run count, because the user's reply always starts a new run. It includes the run IDs and run counts of Workers.

The user replies with a short code derived from the digest. `confirm` accepts it only in a user-created message written after the plan. It refuses agent, scheduled or unknown origins. Autonomous decisions and standing rules have no confirmation path.

**Host contract gate.** The repository does not yet prove which message field shows human origin. Capture this first. If neither messages nor another host-provided user-input receipt can prove it, stop implementation and report the conflict with R3.3. Do not replace it with a caller-set flag.

A process under the same OS account can still forge local files. This matches the documented trust boundary.

### Changes after confirmation

Before each mutation, `next` compares the complete unit with the confirmed baseline. Only these changes are allowed:

- The result of the one outstanding cleanup. In the grouped lane this is the expected `task.settle` command with its intent, receipt and single run. In the direct lane it is the single marked run with its verified final receipt. In both lanes it includes the stage `cleaned-up` and the removal and new dispositions of resources in the compared manifest, and nothing else in the Worker.
- Expected settled, ungrouped and archived states.
- Any run or settled state of a Dispatcher in phases A and B, and the refresh caused by these commands, including its outbox entry and counters. Dispatcher work is judged by what it changes in the records. Before its own archive, each Dispatcher gets a fresh idle check.
- Expected Coordinator turns for milestones or explicit continuation.
- Session disablement, schedule deletion, group closure and unpin.

Another command, task, thread, epoch, commit, dirty file or Worker run voids the confirmation. Work of an unrelated Coordinator does not.

## 10. Ledger

Location: `<git-common-dir>/t3-coordinator-cleanup-v1/<digest(thread)>.json`, with a separate lock. Use mode 0600 in a 0700 directory and the existing private-file helpers.

It stores:

- Format version, revision, repository and thread identity.
- Confirmed plan, baseline, acceptances and confirmation message reference.
- One outstanding step with its request ID, `before` facts, the Coordinator run that issued it, and the host's answer if one was seen.
- Verified results, direct-lane cleanup proof and summary delivery.

It never stores message bodies, bind headers or tokens. Never hold its lock during a subprocess, host call or another workflow lock. Two competing `next` calls use the revision, so only one step is issued.

`preflight` creates no ledger. A damaged ledger blocks and is never reset silently. A completed ledger stays inert and can be replaced by a newly confirmed plan. An active ledger must not be deleted, because direct cleanup and pre-archive facts may exist only there.

## 11. Execution

### Phase A: Workers, one at a time

**One archive owner.** A completed command does not show whether the Dispatcher's archive was refused by the predicate, refused by the host or never tried. The Dispatcher therefore gets no archive call while such a command is open, and only the Coordinator archives.

**Between submit and cleanup.** Grouped cleanup is asynchronous. A commit, file or child worktree can appear after `next` returned the command, and cleanup could delete it before anyone compares again. The Worker therefore checks its inputs once, right before the first deletion.

- **Digest.** `gitfacts.py` computes one digest of the Worker's HEAD, its tracked and unignored changes, its complete `ownership` manifest, and the path, registration, branch, HEAD and such changes of every child worktree. Ignored files are left out, because task cleanup judges each one.
- **Same snapshot.** `next` reads these facts once per call, compares that snapshot with the confirmed baseline, and builds the digest from the same snapshot without another read. A file created in between therefore gives a mismatch in the Worker. The digest is not taken from the confirmation, so the second task of one Worker gets the state that the first cleanup left.
- **Check.** The Worker runs `check-inputs`. It compares only this digest and reads no group items, because nothing in the group changes what may be deleted.
- **Mismatch.** The Worker deletes nothing and publishes the normal receipt with `gitStatusClean: false` and a `summary` that names the reason. The Stop hook then sees a receipt, `settle-cleanup` refuses it, and step 3 below halts. The Worker does the same if the check cannot run.
- **Inventory.** In a cleanup with this digest, only the resources in the compared manifest may be removed: child worktrees, branches, simulators and build outputs. Task cleanup normally also accepts items that are known only from its thread. Here it leaves those in place and reports them as retained. For a task without workflow state the compared manifest is empty, so all such resources stay.
- **Scope.** A cleanup without this digest works exactly as today.

A change after the check meets the existing per-resource checks of task cleanup. New group items do not stop a running cleanup. `next` finds them before the archive.

**Grouped lane: active group**

1. Derive `commandId` from the confirmation ID, group and task. Return `task.settle` with `authSource: "user-confirmed"` and the bound Worker through `group submit --lead --deliver`. Its payload has the worktree path, `archiveBy: "lead"` and the cleanup input digest. The Worker reads it from the frozen command that its cleanup message names. The existing payload is free-form, so no schema changes.
2. Reconcile a delivery fallback with its original request ID and acknowledgment. Then end the turn and wait for the milestone.
3. On every resume, first look for a failure: a `rejected`, `held` or `reconcile_required` command, or a completed cleanup run with no receipt or with `gitStatusClean: false`. Each one halts with its reason, also while the command is still open. The next step is that the Dispatcher ends the command with the existing `group complete --status rejected`. Then a new preflight can plan this Worker again.
4. Otherwise wait until the command is terminal and the Dispatcher is idle. The milestone normally wakes the Coordinator. It may never come if a Worker stops without a receipt, so the wait message tells the user that they can continue here at any time. Every resume starts at step 3.
5. Require the expected command, a settled intent, a bound run and a valid receipt with `gitStatusClean: true`. Accept a local receipt with status `pending_run_verification` when the settled intent proves its run.
6. Check that task cleanup left the expected HEAD and a clean tree. Preserved ignored files and kept child worktrees are reported as retained items.
7. If the Worker has several uncleaned tasks in active groups, repeat steps 1 to 6 for each one.
8. Run the archive step once. If the Worker is already archived, someone else did it. Accept it when the predicate gives no reason except `already_archived` and `thread_not_listed`, and halt otherwise.

**Archive by tidy.** Tidy can archive the Worker between the end of the command and the Coordinator's own archive. This is accepted and gets no reservation. Tidy runs only when a user asks for it and agrees to its plan, it uses the same `archive_worker` predicate, and the settled receipt proves that cleanup ran on the compared inputs. Archive changes no file and can be undone. Step 6 still compares HEAD and tree and halts on a difference, whoever archived the Worker.

The Dispatcher claims every queued command when it wakes. That is its normal work and is not changed. Only the lead can queue a command, and a new one voids the confirmation.

**Direct lane: version 1 Worker or uncleaned Worker of a closed group**

1. Send `/t3-task-cleanup` with `[t3-coordinator-cleanup:<plan12>:<subject12>]`, the task, the worktree, the expected HEAD, the cleanup input digest and a stored `clientRequestId`. The Worker runs `check-inputs` first. On a mismatch it deletes nothing and says so in its receipt, and the run halts.
2. State that no group receipt is to be written. Request a closed JSON receipt in the final reply. Attach a `t3_thread_wait` continuation if the host supports it. Otherwise end the turn and tell the user to continue here when the Worker is done. Every resume calls `next`, which requests the Worker's messages.
3. Bind exactly one run that contains the marker.
4. Require that run to be completed and still be the last run.
5. Match marker, sender, worktree and unchanged HEAD.
6. Check the tree again. If state exists, require a passing gate and stage `cleaned-up`. Removed child worktrees must no longer be registered.
7. Settle the Worker and verify the host state.
8. Archive it with the shared state check and `archive_check`.

Protocol tasks without a state file block. A small direct task without one is allowed with a visible notice, as task cleanup already permits.

**Archive step**

1. Read the thread and listing again.
2. Halt on `lost_message` or incomplete run evidence (section 8). If the Worker is in another sidebar group, return the confirmed `ungroup` action and read again.
3. Run `archive_worker` for grouped Workers, with the task that has the latest cleanup run, or the extracted state check for direct ones.
4. Store `before`, return one archive action, then run `archive_check`.
5. If it returns `unarchive`, execute and verify that action, tell the user to resend the message, and halt. If the host refuses the archive call, record the refusal as described in section 12.

A failed cleanup or archive stops the run. The next Worker is not started.

### Phase B: sessions and groups

Entry requires every Worker to be archived or explicitly retained.

1. Delete each included schedule and prove its absence with a new listing.
2. Run `disable` with the exact group and target, or the exact version 1 Coordinator. For a matched `sessions/default.json`, use `--coordinator default` with its session ID. The call exits 0 with `IDEMPOTENT_NOOP=1` when it finds no file, so the exit code proves nothing.
3. Read the stored session and require `enabled: false`.
4. Halt after a failed schedule deletion, even though `disable` accepts that value. Return the disable action once first, so automatic decisions stop, and report the remaining schedule.
5. Recheck all commands, decisions, tasks, receipts, refreshes and drift. Wait for a refresh created by the cleanup itself.
6. Require an idle Dispatcher, read the group once more, compare it with the confirmation, and close it with `group close --expect-record DIGEST`. Use `--force` only as confirmed. Verify the same group ID as closed.
7. After the close, or when recovery finds the group closed, read its receipts again. Report any that was not confirmed, halt before phase C, and let the user acknowledge it. If the slot already holds another group, halt and report it. Nothing unconfirmed is lost then, because of step 6.

**Close only what was compared.** The digest covers the stored group record without `updatedAt`, and the complete flow record of every `local-v2` task in the group. One function in `communication/groups.py` builds it for the reader and for `close_group`. There is no list of item types that could be incomplete: a new decision, milestone, outbox entry, command or reopened task changes the group record, and a new stage, request or run changes a flow record. `close_group` already reads these flow records under the group lock, in the existing group-to-task lock order. Every grouped flow writer holds the group lock too, so none can write between this check and the close. A flow record that cannot be read refuses the close. On a difference `close_group` refuses before it writes, so the group, its outbox and its bind key stay as they are. This also limits `--force` to the accepted items. The check runs no Git and takes no new lock.

A refusal by this check is a definite answer that nothing changed. `next` compares the unit again and uses the records from that comparison for the digest. If every change is allowed, it returns the close with the new digest. Otherwise the confirmation is void.

A Worker writes a receipt without the exclusive group lock, so a retained Worker can still write one at that moment. This is the same case as a receipt written any time after a close, which the current writer already allows. The file stays on disk, and step 7 reports the Worker and its PR.

If closure is interrupted, read the record. A closed record completes the step. If it is still active, evaluate it again and repeat the idempotent close. Never recreate a bind key.

### Phase C: Dispatchers

Start only when every owned group is closed. Process proven Dispatchers one by one with a fresh idle check, one archive action and `archive_check`.

`not_settled` is ignored for Dispatchers. Already archived ones are skipped. A race restores the thread and halts.

### Phase D: Coordinator

1. Recheck the complete unit and Coordinator activity.
2. Build the final summary: removed worktrees and branches, disk space, archived links, disabled sessions, retained and skipped items. Say that self-archive is next, not that it succeeded.
3. Deliver it in full with `send_to_user`, split at the tool's message limit. Without that tool, use it as the final reply. Continue only if the Coordinator messages show the full summary and a later user message that asks to continue. Any other message halts.
4. Check for new messages, requests and children again.
5. If a fresh listing shows a pin, unpin and verify it.
6. Record `self_retire_issued`, then return self-archive without a `threadId`. Make no later call.

## 12. Recovery

An unchanged target does not prove that a call failed, because it can still be running. `next` therefore uses the stored issuing run:

- **Refusal seen, or same Coordinator run with an unchanged target:** the call failed. Store `refused` as the final state of the step and halt. No later run issues it again under this confirmation. The user fixes the cause, and a new preflight and confirmation follow.
- **No answer seen, later Coordinator run:** first require that the issuing run is terminal on the host. A terminal run makes no more calls. Then read the target. If it is unchanged, evaluate the step again and issue it once.

T3 runs one turn of a thread at a time, so two `next` calls cannot both belong to an active run of this Coordinator.

| Interrupted step | Recovery under this rule |
| --- | --- |
| Group submit | Replay the same command ID and content |
| Direct send | Read all Worker messages. One marked run binds. Several halt. None means that the message was not accepted, so send it again with the same `clientRequestId` |
| Settle, ungroup, unpin | Repeat only if the state is unchanged |
| Archive | If archived, compare with stored `before`. If unchanged, evaluate again |
| Unarchive after a race | Verify the restored state and stay halted |
| Schedule deletion, disable, close | Read the target state and continue only if proven |
| Summary | Reuse delivery evidence, or show it again before self-mutation |
| Self-archive | If still active, repeat the phase D checks. If later unarchived, start a new preflight |

A new confirmation always has a new ID. A command that was rejected under an earlier confirmation is therefore never replayed.

Finished work is derived as finished after a new preflight. If the ledger is lost, direct-lane cleanup must be proven again.

## 13. Files

**New**

- `retirement/{__init__,scope,evidence,gitfacts,preflight,plan,direct,ledger,execute}.py`
- `scripts/t3-coordinator-cleanup.py`
- `skills/t3-coordinator-cleanup/SKILL.md`
- `references/coordinator-cleanup.md`
- `tests/retirement_support.py`, `tests/test_retirement_unit.py`, `tests/test_retirement_flow.py`
- Sanitized host contract fixtures

**Changed**

- The shared helpers and the close flag from section 3.
- `skills/t3-task-cleanup/SKILL.md`: `check-inputs` before the first deletion when a digest is given, and the limit to the compared manifest in that case, and the marker and final-message receipt of the direct lane. Its safety rules do not change.
- `skills/t3-branch-coordinator/SKILL.md`: short pointer.
- `references/sidebar.md`: separate retirement path and the reason `archive_deferred`. Other sidebar behavior stays unchanged.
- `scripts/install-skills.sh` and `tests/test_install.py`: skill, CLI, whole package and reference. Insert the skill before `t3-insights`.
- Root READMEs: 14 skills. Plugin READMEs: 10 skills. Keep both languages in step.
- `.codex-plugin/plugin.json`: version and discovery text.

The Dispatcher skill stays unchanged. It already completes `task.settle` whatever `archive-worker` returned.

## 14. Compatibility and rollback

Group, flow, receipt, command and session formats stay unchanged. So do lock order, exit codes and every existing call. Existing commands get two additions: the reason `archive_deferred`, only for an open command that this skill submitted, and the optional flag `--expect-record`. No check before the call can replace the flag, because a close supersedes undelivered messages. No migration or new dependency is needed.

| Existing state | Outcome |
| --- | --- |
| Version 1 local Worker | Direct lane |
| Completed task, or finished `local-direct-legacy` task, in an active group | Grouped lane |
| Closed group with cleaned Worker | Archive only |
| Archived Worker without receipt and workflow state | `archived_cleanup_unknown`: unarchive and clean, or retain |
| Closed group with uncleaned local Worker | Direct lane |
| Remote Worker with verified cleanup | Archive only |
| Remote Worker without cleanup proof | Normal `task.settle` first, or retain. In a closed group, retain only |
| Items left open in a closed group | Acknowledge. A Worker that they reach is retained |
| Missing worktree with cleanup proof | `already-reclaimed` |
| Missing worktree without proof | Blocker, with retain as the only decision |

To roll back, first check `status`. Let a running grouped cleanup finish normally. Resolve an uncertain archive with its stored `before`. Then remove the skill, CLI, package and pointers. Older versions ignore the ledger folder.

Archived threads can be restored, but cancelled messages must be resent. Closed groups must not be reopened. Deleted child worktrees and branches cannot be restored by this rollback.

## 15. Acceptance mapping

| Criterion | Design | Required tests |
| --- | --- | --- |
| AC1 | Section 5 | Each wrong role, unknown thread, non-Git folder and mismatched host identity. Assert no actions |
| AC2 | Section 5 | Two Coordinators with unrelated damage-free open work. Shared Worker and Dispatcher cases |
| AC3 | Sections 6 to 8 | One changed fact per blocker class, then all combined |
| AC4 | Sections 6, 7 | Missing, stale, malformed, duplicate and contradictory evidence per source |
| AC5 | Section 11 | Request each phase early, also with an altered ledger |
| AC6 | Section 9 | New run, command, thread, epoch, commit and dirty file. Expected changes stay valid |
| AC7 | Sections 8, 11 | Archived Workers and Dispatchers cause no second call |
| AC8 | Sections 10, 12 | Stop before the call, after it and after verification for every step. Compare end state and mutation count |
| AC9 | Section 11 | Queued and running messages during archive. Include a Dispatcher race before the Coordinator resumes |
| AC10 | Sections 7, 8, 14 | Version 1, closed groups, remote Workers, merge commit, rebase and squash |
| AC11 | Section 13 | Isolated installation, missing resources, documentation and all suites in `CLAUDE.md` |

Also test:

- Slot reuse under another lead with zero, one and several rotations. A missing or wrong init item inside the suffix blocks. A carried-over prefix causes no host call.
- Each transport mode, created with the real `group submit`, `task-state` and `remote-state` commands without `--status`.
- One accepted decision and one accepted command against a cleaned and an uncleaned Worker. Preflight blocks or requires retention.
- Every blocker code against active group, closed group and version 1 (I-13). Force-close, halt in phase C, then finish after a new preflight.
- A decision, a milestone, and a completed legacy task that the real `group task-state` command reopens, each between the last read and `group close`, with and without `--force`. The group stays active with outbox and bind key intact. Calls without the flag are unchanged.
- A forced close with an accepted open `local-v2` task whose stage or run the real grouped CLI changes after the last read. The group stays active, although the open task IDs are the same.
- A Worker receipt between the last read and `group close`, and after it. The run halts before phase C and reports it, also after an interruption and after a reuse of the slot.
- HEAD, an expendable unignored file, a child checkout, and a new removable `replaySlots` entry at its exact HEAD, each after submit and before the Worker's run, in both lanes. Nothing is deleted, no settlement or archive follows, and the Stop hook does not block the Worker.
- An expendable file created between the comparison and the submit, and a build output known only from the Worker's thread, in both lanes. Both stay in place.
- A direct Worker that removes a listed child worktree reaches settle and archive under the original confirmation. A second run or a change to an unlisted resource voids it.
- A tidy archive after the command ended. It is accepted with an unchanged HEAD and halts with a changed one.
- A new group decision after submit. Cleanup may finish, but nothing is archived and the run halts.
- A completed cleanup run with no receipt, and `held` and `reconcile_required` commands. Each one leaves the wait with a specific halt.
- Two finished `local-direct-legacy` Workers in one group finish under one confirmation.
- A cleanup receipt with `gitStatusClean: false`: no settlement, a halt, and a new plan after the command was rejected.
- The real Dispatcher completion path with `archiveBy: "lead"`: no archive call while the command is open, and a normal one from `archive-worker` and tidy after it. A host refusal of the Coordinator's archive causes no second call, also in a later run. An interrupted call without an answer is tested separately.
- A retained missing worktree together with a pending milestone and an unconsumed publication receipt. All are reported. A missing and a foreign path are each tested with a Worker breaker marker, and no Git command targets either path.
- An archived, uncleaned Worker with only an active build output or simulator left, and one with only a closed pre-existing simulator and a retained worktree. An archived Worker without receipt and state blocks until it is retained.
- An indentation-only difference, an exact local squash, a rebase and a revert, in real Git repositories.
- A second Worker with a moved or dirty child worktree. The first Worker gets no action.
- An ignored `.tmp` file before and after cleanup.
- An unarchived cleaned Worker with a cancelled message.
- A Worker with two active tasks, and one with mixed lanes.
- `confirm` in a later Coordinator run with otherwise equal facts.
- A `task.settle` rejected before its freeze, then confirmed again. The new command ID is different and wakes the Dispatcher.
- `sessions/default.json` of this and of another Coordinator, a symlinked session, and a damaged session of another Coordinator.
- A recorded path in another repository, and state without its lock.
- Preflight without changed files or created locks.
- A queued abandoned command combined with pending grouped cleanup.
- A Worker in a user-made sidebar group.
- A closed but enabled session, unknown patrol and failed schedule deletion.
- Two concurrent `next` calls, a repeated `next` in one run, a later run while the issuing run is active, and an altered ledger.
- Summary before unpin, and no action after self-archive.
- Unchanged sidebar results after the helper extraction.
- No import from `t3-flow.py` to `retirement`.

Mocks cannot prove self-archive. Before release, retire a disposable Coordinator with one grouped and one direct Worker.

## 16. Implementation order

1. **Capture host contracts.** Verify message origin, current-message visibility, complete message reads, schedules, PR shapes, live children, send deduplication, terminal state of interrupted runs and self-calls. Stop if human confirmation cannot be proven.
2. **Extract shared helpers.** Run the existing sidebar and Autonomous suites.
3. **Build scope.** Complete AC1, AC2 and provenance tests first.
4. **Build evidence and Git facts.** Cover freshness, paths, gates and merge proof.
5. **Build preflight and plan.** Complete the blocker catalog and acceptance rules.
6. **Build ledger and confirmation.** Cover damage, revision conflicts and changed baselines.
7. **Implement phase A.** Start with grouped cleanup, then archive-only and direct lanes.
8. **Implement phases B to D.** Test interruption at every step.
9. **Package and document.** Update the installer, skills, reference and READMEs.
10. **Verify the final HEAD.** Run every suite in `CLAUDE.md`, then the disposable live retirement.

Steps 2 to 6 can be reviewed as a read-only change. Ship steps 7 to 9 together.

## 17. Remaining risks

- **Archive is not conditional.** Worker and Dispatcher races are detected and restored. A race during self-archive cannot be checked by the archived session.
- **An included session or patrol can act during phase A.** Recommend disabling it before confirmation. Any foreign command it submits voids the plan.
- **Dispatcher failure halts the run.** Use the existing rotation path. The new epoch requires a new confirmation.
- **Other repositories may reference a Worker.** The locked scope forbids that scan, so the Dry-Run states this limit.
- **Cleanup is not atomic with the last check.** The input check and `--expect-record` cover what can be lost. Section 11 lists what can still happen after them and where it is reported.
- **Large units take many turns.** Workers stay serial so that one failure prevents the next mutation.
