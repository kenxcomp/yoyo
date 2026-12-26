# Design: Coordinator cleanup blockers

Paths are relative to `plugins/t3-workflow/` at baseline `573e03dd88aa2cdc423e30eaa158f67e9763d84b`.

## 1. Approach

Three facts are treated as proof today although they prove nothing: a run count as the limit of an ordinal, a global total as completeness, and any open record as live work. The design replaces each with the narrowest fact that does prove the point.

- **Runs:** before-and-after comparison of one thread.
- **Listings:** a complete page chain per project in which an owned thread really lives, plus the individual read of every owned thread.
- **Leftovers:** one shared rule for items of a settled task. Settlement closes them in one atomic write. Historical ones need the user's acceptance, which is valid only inside that confirmed retirement. In both cases a held command of a settled task can no longer be executed.

No JSON schema, CLI option, blocker code or subject form changes, and no data is migrated. Only the content of the private ledger's `plan` object changes in two places (3.3 and 5.3).

## 2. Bug 1: run counts (R1)

- Delete the comparison at `retirement/evidence.py:148`. Keep `_count` and the ordinal check at `:146-147`.
- Keep `WorkerView.lost_message` (`retirement/facts.py:148-151`) and `newer_run` (`sidebar/archive.py:138-142`). `runCount > ordinal` still proves a cancelled message.
- Keep `archive_check` and `_worker_changes`. They compare two observations and work for any ordinal.

**What can no longer be shown.** If a thread's ordinal is ahead of its count, a message that was cancelled before the first observation can stay hidden. An unarchived or archived Worker with `ordinal > runCount` gets the note `lost_message_not_checked` in `dryRun.threads[].notes`. The contract also says that equal numbers are no proof that nothing was ever cancelled. Changes after the confirmation and during an archive stay provable.

## 3. Bug 2: listings (R2, R3)

### 3.1 Which projects are listed

The records give only the first guess. The thread reads decide. This applies per environment.

| State of the evidence | Listings |
| --- | --- |
| The recorded project of an owned thread is unknown | one listing with subject `*` and `allProjects=True`. It stays the only one. |
| All recorded projects known, not every thread read usable yet | one per distinct recorded project |
| All recorded projects known, every thread read usable | one per distinct real `projectId` of the existing, unarchived owned threads. A recorded project in which none of them lives is dropped. |
| As above, but such a thread shows no `projectId` | the single `*` listing |

`scope` has no evidence and shows the first or second row. `collect` and `load` use one shared function over the thread results that they have just read, so both always ask for the same requests. The thread requests are therefore read before the listings. A wrong, moved or deleted recorded project costs at most one more collection round and can never block by itself. (The host answers `invalid_request` for a project that it does not know, so a listing for it can never succeed.)

A pure function in `retirement/scope.py` maps each owned key to its recorded projects, or to unknown:

| Owned thread | Source |
| --- | --- |
| Coordinator, Dispatcher | `group["project"]` of each owned group; for version 1 `host[1]` of the flow records, those without a bound Worker (`scope.unbound`) included |
| Local Worker with a flow record | `host[1]` and its group's project |
| Local Worker of `local-direct-legacy` or `non-shared-legacy` | `group["project"]` |
| Declared cross-repo Worker | `guard.frozen_target(...)["projectId"]` |
| Any other Worker of a linked environment, or an unreadable or empty source | unknown |

If sources name several projects, all of them are the first guess. A damaged launch envelope means unknown, and its existing record blocker stays.

### 3.2 Requests

- `listing`: the subject is the project ID, or `*`. Arguments are `projectId` (or `allProjects=True`), `includeSubagents=True` and `limit=100`.
- `active_children`: exactly one per environment, always (3.3).
- `argv` stays null, and `environmentId` is added for a linked environment as today.
- `_read_thread` accepts an absent or null `projectId` and rejects another type.

### 3.3 A working child of the Coordinator

`active_children` is a separate request kind with subject `*`:

`t3_thread_list(allProjects=True, includeSubagents=True, statuses=[preparing, queued, starting, running, waiting], limit=1000)`

- The statuses are the complement of `archive.IDLE_STATUSES`. A test compares the two sets.
- Its rows feed only `Unit.children`. They never prove that an owned thread is listed and are not compared with listing rows.
- It must be one complete response: one page, null cursor, and as many distinct threads as its total. Several pages are `evidence_missing`, because equal totals cannot prove that nothing moved between two requests. One response is one consistent answer, so no running child can be missed. The host accepts this limit. If it ever returns less than all active threads, the cursor is not null and the check blocks until fewer threads are active.
- Missing or malformed evidence blocks with the usual evidence codes. `coordinator_busy` therefore covers every child with an active status in every project.

**Interpretation of locked decision 2 and AC3.** Both govern the `listing` requests that prove owned threads. These name exactly the known projects, and `*` stays the fallback. The status query returns only threads that are active now, so it brings back neither the thousands of rows nor the total drift. The host has no filter by parent, background task or pending input. On the live host, every thread with unfinished background tasks that the query returned had the status `waiting`, so the query covers the usual form of this work too.

**Remaining gap, which the user confirms explicitly.** A child whose status is idle but that has unfinished background tasks or waits for input is seen only in a listing. It can be missed in an unlisted project, or in a listing that changed while it was read. `dryRun.notChecked` and `mustInclude` therefore contain `idle_children` in every clean plan, without exception, because no count of a paged listing proves that nothing moved between two requests. Later collections of the confirmed run then never need a text that the user has not seen.

`confirm` stores `plan.disclosed = ["idle_children"]` in the ledger. A run that an older version confirmed has no such entry. While such a run is active, `collect` and `load` keep the evidence that it was confirmed with: the single `*` listing per environment, whose pages must also show equal totals and as many distinct threads as the total, as today. So the run never relies on a narrower view than its user confirmed, and needs no stop, no recovery path and no new confirmation. Its order of steps, waits and recoveries does not change. Only receipts follow the new rule (5.3). The cost is that such a run gets no relief from Bug 2 until it ends. That is acceptable, because it could only be confirmed on a host where this evidence is obtainable, and unusable evidence never ends a run.

`confirm` refuses a confirmation whose Dry-Run did not show this text. Nothing passes silently.

### 3.4 Merged view

`Unit._cross_check` builds one map per environment, eagerly and before any other reader: the union of the environment's listings.

- It is `None` if any required listing is unusable.
- Two different rows of one thread in two listings are `evidence_invalid`, reported against the later of these two requests. `next` therefore halts on it like on every evidence problem.
- `row`, `_cross_check`, the pinned state and the sidebar group use only this map. `children` uses it plus the `active_children` rows.
- `_cross_check` reports against a listing that was really requested: the one of the thread's real project, else any of the environment. `Evidence.problem` needs an existing request.

### 3.5 Page rules

The cursor of `t3_thread_list` is the offset of the next row. A page that starts at offset `s` and has `n` rows ends with the cursor `s + n`, or with null when `s + n` is its own `total`. This was checked on the live host (limit 2: cursor 4 gives 6 of 12; cursor 100 gives 102; cursor 452 gives one row, null and the total 453). So the pages themselves prove whether they are adjacent, and the evidence format does not change.

Checked in this order, with `s = 0` for the first page:

| Condition | Result |
| --- | --- |
| `threads` is no list, or pages and other objects are mixed | `evidence_invalid`, as today |
| `total` absent, negative, boolean or no integer | `evidence_missing`, as today |
| A page without the field `nextCursor` | `evidence_missing` |
| A cursor that is neither null, a non-negative integer (no boolean) nor a non-empty text | `evidence_invalid` |
| The last page has any cursor, also an opaque text such as `more` | `evidence_missing`, as today |
| An earlier page has a null cursor, one that is not `s + n`, one that is not below its own total, or no rows | `evidence_missing` |
| A `parentThreadId` that is neither null nor a non-empty text | `evidence_invalid` |
| The last page has rows and `s + n` is not its own total | `evidence_missing` |
| The last page has no rows, except as the only page with total 0 | `evidence_missing`. An empty page does not show its offset. It appears only when the set shrank while it was read, and the next collection resolves it |
| Totals differ between pages, or repeated rows make the number of distinct threads differ from a total, and the chain is complete | usable |
| Two different rows of one thread | `evidence_invalid`, as today |
| A row or page of another project in a project listing | `evidence_invalid` |
| An owned unarchived thread in no row | `evidence_missing`, as today |

- A canonical decimal text counts as its number, because an existing fixture uses one.
- A single page must match its own total, as today. Nothing can drift within one response.
- A plain array without pages stays accepted.
- `sidebar/observations.py` is not changed.

## 4. Bug 3: settlement closes leftovers (R4)

### 4.1 Shared owner

A new module, `communication/settlement.py`, is used by settlement, by all publication readers and by the retirement. It imports nothing from `sidebar/` or `retirement/`.

- **Ownership.** An item belongs to its own `taskId`. A decision without one belongs to the task of its `commandId`. If both exist and differ, it belongs to no task.
- **Candidates.** Commands with status exactly `held` except the settling command, decisions that are still open, and valid `pub-*` receipts of the task that are `actionable`.
- **Unfinished work.** Items of an unfinished `pendingGroupConvergence` are left alone, and all other candidates are closed. Use `extract_convergence_targets`. A command is owned if `command_matches_convergence_targets` matches **or** it is in `activeConfirmCmds`, because the matcher exempts that set. Decisions in `closingWorkerDids`, `closingConfirmDids` and the frozen notification, and the receipt with the convergence's `receiptId`, are owned too. If `pendingContinuationCheck` names a `pub-*` receipt that is being closed, the check waits only for this receipt. The same write removes the check and keeps its content in the new entry (4.2). A check for a `cont-*` or `result-*` receipt stays, as today.
- **Closing** the candidates, and answering which items a given command closed.
- **`receipt_state(...)`:** the present flow classifier first. Only if that says `actionable`, a matching entry in `supersededReceipts` gives `superseded_stale`. Receipt ID and content digest must both match, so a changed file is actionable again. The content digest is always computed from the whole sidecar as read, without `recordedAt` (`continuation.canonical_payload_digest`). `reconcile` keeps the sidecar as read for this check, because it adds `receiptId` and `payloadDigest` in memory before its two dispositions. The stored `payloadDigest` is not trusted, because no reader verifies it, and old receipts lack it. Writer and readers share this helper.
- **No worktree input.** For a settled task the writer classifies a publication without the current HEAD and PR URL, as `compute_task_drift` does. A publication for an older commit is therefore closed too.

### 4.2 Stored form

Everything is in the group record, with one timestamp per settlement.

| Item | Form |
| --- | --- |
| Command | `status: "rejected"`, `rejectedReason: "superseded_by_settlement"`, `rejectedAt`, `supersededByCommandId`, `supersededFromStatus: "held"` |
| Decision | existing transition to `superseded`, reason `task-settled`, with the settling command ID |
| Publication | append to `tasks[t].supersededReceipts[]`: `receiptId`, `contentDigest`, `kind`, `reason: "task-settled"`, `supersededByCommandId`, `supersededAt`, and `continuationCheck` if a check was removed |
| Pending outbox items of closed commands and decisions | `state: "superseded"` |

- `error`, `holdReasons`, `heldAt`, claim and permit fields stay. Do not call `_finalize_command_completion`: it can overwrite `error`, mark a launch task as rejected and count operations.
- `rejectedReceipts[]` is not used. It means a rejection by the user and would revive the Worker's publish debt (`policy/stop_debt.py:203`).
- `settledPublications[]` is not used, because nothing was verified.
- Receipt files, frozen envelopes and flow records are not written.

### 4.3 Flow in `settle_cleanup --confirm-organized`

1. Take the group lock and run all present checks.
2. For a `local-v2` task, read the flow record under the task lock without writing (`group -> task`). `_flow_record_absent` is checked first. Other modes use an empty record.
3. Set `settled`, `settledAt` and `status`.
4. Close the candidates in the same in-memory group record. For declared cross-repo tasks, `guard.close_questions` keeps its signature, clears the recheck flag and delegates the decisions.
5. One atomic replacement publishes everything. The answer gains `closed` with the closed IDs and anything deferred.

| Event | Result |
| --- | --- |
| Crash before the replacement | Nothing changed; the retry does all of it |
| Crash after it, or a replay | `already_settled`, no change |
| Flow record absent (no directory or no file) | No convergence can exist, so all candidates are closed |
| Flow record present, lock file absent | Nobody holds the lock. The record is read without it |
| Task lock busy | The command fails without a write and can be repeated. `communication/store.py` raises its own subclass of `ValueError` for this case, so no text is compared |
| Flow record damaged | Settlement succeeds as today, closes no leftovers and reports them as deferred, because convergence ownership is unknown |
| `pub-*` file damaged | Not closed; it blocks as today |
| `pub-*` file arrives during or after settlement | Stays actionable; preflight offers `acknowledge` |

### 4.4 Readers of the publication state

These switch to `settlement.receipt_state` in the same commit as the writer:

- `communication/drift.py`, `reconcile.list_candidates`, `_eval_worker_wake_unacked` in `policy/stop_debt.py`, and `open_receipts` in `retirement/preflight.py`;
- the Worker replay in `scripts/t3-flow.py`;
- `reconcile` of one receipt ID. If the flow record says `proceed` and the receipt is superseded, the answer is `duplicate` with the kind `superseded_by_settlement`, both in the read-only phase and under the group lock. So a wake that was queued before the settlement writes nothing and sends no milestone. There is no override: after a settlement nobody needs this verification. A queued `reconcile.confirm` for such a receipt is rejected by the Dispatcher.

At the first delivery and in the replay, `_emit_worker_delivery_meta` evaluates the group-aware state after the task lock is released, so a closed publication wakes nobody.

These stay as they are:

- `_eval_worker_pr_published_unreported`. A closed publication still proves that the Worker reported it.
- `execute._late_receipts`. Its group record is gone, so it stays fail-closed.
- The work lists `reconcile.list_candidates`, stop guard and replay keep passing HEAD and PR URL. A publication for an older commit is no work for anybody.

`sidebar/records._check_group` checks the shape of `supersededReceipts`.

### 4.5 A held command of a settled task is never executed

One predicate beside `authorize_command` in `communication/group_store.py`: the command has status `held`, the `cleanupIntent` of its task has `settled is True`, and it is not the command of that `cleanupIntent`.

The settled cleanup of the task is the only fact that decides. The rule reads no epoch, no time and no task status: `group remote-state` and `group task-state` can change that status for a legacy task without touching the settlement. The rule is the same for a hold from before and from after the settlement. A command that is submitted after the settlement can still be claimed and executed. If the Dispatcher holds it, it can only be rejected, and the work is submitted again under a new command ID. This is a deliberate limit. Any distinction between the two kinds needs an order that old records do not contain, and a later hold on a finished task is as dead an end for the retirement as an earlier one.

`group freeze-cleanup` refuses to replace a settled `cleanupIntent` while the task still has such a hold, and names the holds to reject first. So a second cleanup cannot remove the fact that the rule depends on. The retirement never runs into this: a hold on a task that needs another cleanup already blocks its plan (5.1).

Every entry point that could carry such a command forward refuses it before any other effect:

- `group claim` skips it in bulk and refuses it by ID.
- `authorize_command` refuses it, and so do both forms of `group permit` (`group_commands.permit`, `standing/group_engine.permit`).
- `group verify-merge` answers `hold` with the reason `command_of_settled_task` and changes nothing. This gate does not use `authorize_command`.
- `group complete` accepts only `--status rejected`, without a claim of the current epoch, as for a `queued` command. Every other status is refused, `held` and `reconcile_required` included, so the command cannot leave the state that the predicate describes. The present convergence and cross-repo checks of a rejection stay.

**Unfinished convergence.** A `reconcile.confirm` that an unfinished `pendingGroupConvergence` owns is the one exception. Its effect was authorized and committed before the settlement, and only the recovery may finish it: `group reconcile --resume-convergence`, or a `group reconcile` that finds the convergence, applies the committed actions once and completes the command, as today. The gates above still refuse the command, the generic `group complete` refuses every status including `rejected`, and `freeze-cleanup` names the convergence to resume instead of a command to reject. 4.1 and 5.1 already leave such items alone and never offer them.

So the Dispatcher can always end the command, but never start new work with it.

This gives a historical held command the same meaning as one that a settlement closes now. It stays visible and keeps blocking until somebody rejects or accepts it. The wake for another cleanup can therefore not execute it, whatever its epoch is.

## 5. Bug 3: historical leftovers (R5, R6)

### 5.1 Qualification

A new, small `retirement/settled.py` applies the shared rule to the retirement's views and keeps `preflight.py` below 500 lines. All of this must hold for the task:

- raw `status == "settled"` and `cleanupIntent.settled is True`;
- no unfinished convergence and nothing in `use.leftovers()`;
- `archive.cleanup_failures(use)` is empty;
- its Worker, if it has one, does not list the task in `view.uncleaned`. So work after the cleanup, or a remote cleanup without a verified receipt, does not qualify.

| Item | Decision |
| --- | --- |
| Held command that the predicate of 4.5 finds, whenever it was submitted, also while another task needs a cleanup | `abandon-at-close` |
| Open decision | `abandon-at-close` |
| Unconsumed `pub-*` receipt, active group | `acknowledge` |
| Anything in a closed group | `acknowledge`, as today |
| Anything else | as today |

`open_receipts` classifies a publication of a settled task without HEAD and PR URL, like `compute_task_drift`, in an active and in a closed group. Both then name the same receipts, and an older publication is one `receipt_unconsumed` with a decision instead of a `group_drift` without one. Because the rule does not depend on the group's status, the close can neither hide a receipt nor bring up a new one. A group that was closed before the upgrade can therefore show an older publication that is hidden today; it needs one `acknowledge`.

### 5.2 Cascade

- `sidebar/archive.py` gets `reaching(repository, key, exempt=None)`, which returns the exact commands and decisions that reach a Worker, and for each whether its own task is one of the Worker's tasks or only its frozen envelope names the Worker. `record_failures` is built on it with unchanged results.
- `Evaluation` gets the accepted names, in both passes of `Decision` and while a run is executed.
- `_reached` leaves out `open_command` or `open_decision` only if for **every** reaching item of that kind:
  1. its own task is one of this Worker's tasks. An envelope that names another task's Worker is never waived;
  2. it qualifies (5.1);
  3. it is accepted, and in preflight its blocker was really added with a decision. An acceptance that no blocker offers stays `acceptance_invalid` and clears nothing.

  An `open_task` that reaches the Worker still counts.
- `phases.archive_failures` applies conditions 1 and 2 to the records just read, and condition 3 to the ledger's accepted names. `_archive_worker` and `execute._archived` pass these names.

**Names.** An item is matched by group and item ID under its open code or `closed_group_item`. In preflight only the code of a current blocker can be accepted. During a run, an item accepted as `open_command` stays accepted after this run has closed the group. Without that, a retained Worker or one that somebody else archived would void the run after `close-group`.

The sidebar predicate gets no waiver parameter, so `archive-worker` and `tidy` cannot accept leftovers.

### 5.3 An acknowledgment covers the content that the user saw

The confirmed facts of a group get `receipts`: for every receipt that `open_receipts` lists, its ID and the content digest of 4.1. The public form stays `receipt_unconsumed:<group>/<receipt>`.

- The facts are part of the plan digest. A receipt that is replaced between preflight and confirmation changes the code, and `confirm` answers `plan_changed`.
- A confirmed plan is clean, so every receipt in its facts is an accepted one. The ledger keeps receipt acceptances only there. Their names are left out of `plan.accepted`, and the readers of that list (`_compare`, `_late_receipts`) take them from the facts.
- An older version finds no acceptance for the receipt in such a ledger. It verifies the outstanding step, including an archive recovery, and then stops at the open receipt. So a rollback needs no extra step, and an acceptance by ID alone cannot come back.
- During the run, a listed receipt whose digest differs from the confirmed one voids the confirmation with the field `receipts`. One that is no longer open is no change here, and a new one is a blocker of its own.
- `execute._late_receipts` leaves out an accepted receipt only if its digest is the confirmed one.
- A run confirmed before the upgrade has no `receipts` in its facts. A receipt that is still open is then not accepted, because nobody knows which content the user saw. The ordinary comparison stops the run at it, after the outstanding step and any wait or recovery, and a new confirmation shows the receipt.
- A receipt that changes or arrives between the last comparison and the close cannot be excluded by the close command: the writers of receipts hold only their slot lock, never the group lock. The next `next` finds it, because the rule of 5.1 is the same after the close, and halts with `late_receipt`, as today for every receipt that arrives in this gap. The new preflight shows it again.

## 6. Confirmed runs (R7)

A confirmed plan cannot contain a held command or an unconsumed publication of a task that it still has to clean: both block without a decision, and an open decision forces `retain`. So the only leftover that the run's own settlement can close is a question that arises during the cleanup.

`_group_changes` therefore ignores a changed **decision** only if all of this holds in the live record:

- its baseline value was `open`, or it did not exist yet;
- it is `superseded` with the reason `task-settled`, and `resolvedByCommandId` is the settle command that this confirmation derives for the decision's own task;
- the `cleanupIntent` of this task names the same command and is settled. So the command was really issued and finished.

There is no exception for commands. A new, changed or closed command that this confirmation did not submit still voids it, and so does a decision that is still open. The `flows` digest needs no exception, because settlement writes no flow record. A publication that arrives after the confirmation and stays open is still reported.

## Invariants

- **I-1.** Qualification does not depend on when an item was created. An item qualifies only if its task is settled, has no unfinished work, passes `cleanup_failures` and is not uncleaned.
- **I-2.** Only `held` commands are closed or newly offered. The settling command is never closed by itself.
- **I-3.** `result-*`, `cont-*` and `cleanup-*` receipts are never touched or newly offered.
- **I-4.** No file or audit field is deleted, and no closure claims a verification.
- **I-5.** Settlement and all closures are one atomic replacement of the group record. A replay changes nothing.
- **I-6.** Items owned by an unfinished convergence are not changed. A continuation check ends only together with its closed publication, and its content is kept.
- **I-7.** An acceptance names one exact item and counts only in the confirmation that contains it. For a receipt it also counts only for the content that was confirmed, also after a rollback.
- **I-8.** A Worker is archived with leftovers only if every reaching item belongs to one of its own tasks, qualifies, was offered and is accepted at that moment.
- **I-9.** `archive-worker` and `tidy` never accept leftovers.
- **I-10.** Every owned thread has its own read, and every unarchived one a matching listing row from a complete page chain. A recorded project alone never blocks.
- **I-11.** Every environment has a usable `active_children` result from one complete response, and every clean plan discloses `idle_children`. A run that was confirmed without this disclosure keeps the full listing and the count rule of its confirmation.
- **I-12.** All live readers of a publication's state use the same group-aware function. For a settled task, settlement, drift and preflight also use the same inputs, whether the group is active or closed.
- **I-13.** The plan digest contains neither notes nor `notChecked`.
- **I-14.** While a task's cleanup is settled, a held command of it, except the settling command, can only change to `rejected`, or be completed by the recovery of the unfinished convergence that owns it. No gate claims, permits, authorizes or merges it, and the settled cleanup cannot be replaced before.
- **I-15.** A confirmed run tolerates no change of a command that it did not submit.

## 7. Files

| File | Change |
| --- | --- |
| `retirement/evidence.py` | Count rule, requests, `active_children`, page rules, listings after the thread reads |
| `retirement/scope.py` | Recorded projects of the owned keys |
| `retirement/facts.py` | Merged rows, children |
| `retirement/admission.py` | Same listing requests in `collect` and `load_unit` |
| `retirement/settled.py` (new) | Qualification and accepted names |
| `retirement/preflight.py`, `plan.py`, `phases.py`, `execute.py` | Decisions, cascade, note, `notChecked`, archive filter, allowed changes |
| `sidebar/archive.py`, `sidebar/records.py` | `reaching`; shape check |
| `communication/settlement.py` (new) | Shared rule, closing, receipt state |
| `communication/group_receipts.py`, `drift.py`, `reconcile.py` | Call, readers, and the check of 4.5 before a new cleanup is frozen |
| `communication/group_store.py`, `group_commands.py`, `store.py`, `standing/group_engine.py` | Predicate of 4.5 and its gates; own error class for a busy lock |
| `crossrepo/guard.py` | `close_questions` delegates |
| `policy/stop_debt.py`, `scripts/t3-flow.py` | Group-aware receipt state |
| `references/coordinator-cleanup.md`, `communication.md`, `cross-repo.md`, `sidebar.md` | Contract |
| `skills/t3-coordinator-cleanup/SKILL.md`, `skills/t3-branch-dispatcher/SKILL.md` | Accept items instead of `worker_reached`; `idle_children`; settlement result, refused claims and superseded receipts |

`crossrepo/`, `policy/`, `standing/`, `scripts/` and `skills/` are outside the PRD's directory list. The edits there are small and follow from the behavior map, B11 and R8.

## 8. Compatibility and rollback

| Situation | Behavior |
| --- | --- |
| Old group record, new version | A missing `supersededReceipts` means none; historical leftovers need acceptance |
| Held command of a settled task, new version | It can be rejected or accepted, no longer claimed, completed or resumed. An unfinished convergence still completes its own command |
| New record, older version | Commands and decisions are terminal; a closed publication is reported as open again, so it blocks more, never less |
| Run confirmed before the upgrade | It continues with the full listing and today's count rule. The new listings apply from the next confirmation on. If a receipt is open, the comparison stops the run and a new confirmation is needed |
| Run confirmed by the new version, older version | The disclosure entry is ignored. The run continues, unless it has an accepted receipt: the older version finds no acceptance for it and stops |
| Revert of the PR | No data conversion; closed publications block again |
| Revert during a confirmed run with accepted leftovers | The run stops; a new plan is needed |

Preflight decisions and the archive filter must be reverted together. The fixes for Bugs 1 and 2 can stay without Bug 3.

## 9. Acceptance mapping

| ID | Design | Tests |
| --- | --- | --- |
| AC1 | 2 | 357/354 for Coordinator, Worker and Dispatcher through to `done`; invalid counts and an unreadable run ID stay blocked |
| AC2 | 2 | With the same offset: message during the archive gives `unarchive-worker`, then `new_run`; an unexpected run gives `confirmation_void` |
| AC3 | 3.1–3.4 | Exact `listing` count and arguments for one and several projects, version 1 with and without a bound Worker, local and linked cross-repo targets, a linked `local-direct-legacy` Worker, and unknown; one `active_children` request per environment; a wrong recorded project, one that the host refuses, and a moved thread without `projectId` each resolved in one more round; working child in an unlisted project gives `coordinator_busy`; `idle_children` is shown and required; an active run without the stored disclosure requests `*`, rejects different totals as `evidence_missing` without ending, sees an idle child with background work in another project, and continues through `wake_unsent`, an archive race and to `done`; the next confirmation uses the project listings; the same run with an open receipt that was accepted by name stops at it |
| AC4 | 3.5 | Every row of the page table, a lost first, middle and second-to-last page, a lost page before an empty last page, a balanced shift with equal totals and distinct rows that hides an idle child with background work (the plan shows `idle_children`), conflicts across listings in `preflight` and `next`, absent owned thread, `active_children` with a wrong total and with two pages |
| AC5 | 4 | Each transport mode; flow record absent, without lock file, busy and damaged; receipt without `payloadDigest`; receipt that is replaced after the settlement, with another HEAD and the old `payloadDigest`; publication for an older commit; a check that waits for the closed publication, and one for a `cont-*` receipt; queued publication wake handled after the settlement, also for an unchanged receipt without `payloadDigest` and for a settlement between the two checks of `reconcile`; audit fields; byte-identical receipts; decision linked only by `commandId`; two-task conflict; other tasks and statuses unchanged; item-level convergence ownership including the active confirmation command; failure before the write; replay |
| AC6 | 5, 6 | Synthetic group with 31 settled tasks, three held commands, six decisions and five publications, one of them for an older commit and one of the holds submitted after its task was settled, retired in one confirmation |
| AC7 | 4.5, 5 | Every strict negative; settled task with a later run, without `cleanupRunId`, with another binding, and remote without a verified receipt; partial acceptance; acceptance that is not offered; accepted command whose envelope names a second Worker, which stays blocked; held commands of the same and an older epoch beside a pending cleanup, which proceeds while bulk claim, claim by ID, authorization, both permits, `verify-merge` and every `complete` status except `rejected` refuse them through the real CLI, also after `remote-state` changed the status of a legacy task; a `task.steer` that is submitted, claimed and held after the settlement, accepted and retired like an earlier one, with and without another pending cleanup; `freeze-cleanup` of a second cleanup, refused while the hold is open and accepted after its rejection; a held `reconcile.confirm` that owns a committed convergence of a task settled meanwhile, which every gate refuses and `--resume-convergence` completes exactly once; `archive-worker` and `tidy` refuse |
| AC8 | all | Suites of the completion evidence and the reporting-guard tests |
| Receipt content | 5.3 | Accepted receipt replaced with another HEAD and the same ID, before `confirm`, before `next` and after the slot was reused; an unchanged receipt without `payloadDigest` passes; `plan.accepted` names no receipt, and the comparison of the older version stops at the open one; the real `close-group` command of `next`, run after an accepted publication was replaced with another HEAD or a new publication for an older commit arrived, is followed by `late_receipt` and a preflight that shows the receipt |
| R7 | 6 | A question raised and closed during the cleanup keeps the run; the same closure by another command or for another task, a question that is still open, and a new command that was held and then closed by the settlement void it |
| B11 | 4.4 | After a settlement, board, idle, drift, candidates, stop guard and Worker replay all show nothing open for the task; no new publish debt |
| B12 | 4.3 | Late publication before the preflight and after the confirmation |
| Closed group | 5.1, 5.2 | Older publication of a settled task needs `acknowledge`; one of an unsettled task is classified as today; cascade with `closed_group_item`; retained Worker after this run's `close-group` |

**Fixtures.** `MemoryHost.send` and `RetirementHost.add` and `message` derive ordinals from `runCount`. Add an ordinal offset with default zero. `RetirementFixture.answer` must answer `active_children`.

**Existing expectations that change:**

| Test | Change | Reason |
| --- | --- | --- |
| `test_retirement_plan_unit.py:343` | `runCount=0` below the ordinal is valid; negative and boolean cases replace it | Decision 1 |
| `test_retirement_plan_unit.py:267` | The listing subject is the project | Decision 2 |
| `test_retirement_plan_unit.py:252-253` | The request kinds include `active_children` | Decision 2 through R2 |
| `test_retirement_flow.py:140` | `notChecked` has the additional entry | Decision 2 through R2 |
| `test_retirement_plan_unit.py:799-808` (`test_the_texts_that_the_user_must_see`) | The exact set has the additional text `idle_children` | Decision 2 through R2 |

These must pass unchanged: the pending cursors `more` and `still-more` and the wrong totals of a single page (`test_retirement_plan_unit.py:345-348`, `test_retirement_recovery.py:258-267`), `test_open_items_of_an_active_group`, `test_active_publication_receipt_is_fix_only`, `test_open_command_cannot_be_abandoned_while_grouped_worker_needs_cleanup`, `test_settlement_closes_only_the_questions_of_its_task` and `test_the_catalog_matches_the_contract`.

## 10. Order of work

Each step starts with failing tests and is its own commit.

1. Ordinal offset in the fixtures, count rule and note (AC1, AC2).
2. Page rules with the `*` subject (AC4).
3. Projects, merged rows, listings after the thread reads, `active_children` and disclosure (AC3).
4. `communication/settlement.py`, settlement, the gates of 4.5, cross-repo delegation and all receipt readers together (AC5, B11).
5. Preflight decisions, cascade and archive filter together (AC7).
6. Allowed decision change of a confirmed run (R7).
7. Complete synthetic incident (AC6).
8. Contract, skills and all suites (R8, AC8).

Steps 1 to 3 are independent of the rest. Step 5 needs step 4, and step 6 needs its closing command ID.

## 11. Risks and checks during implementation

- **Archive filter too broad.** This is the most serious risk. Verify I-7 to I-9 with a Worker that one accepted and one foreign item reach.
- **Host facts.** The status filter, its full rows and the offset cursor were observed on the live host on 2026-12-26. The fixtures must show the same shape. If a later host version pages differently, listings block as `evidence_missing` and never pass wrongly.
- **Held commands without `taskId`.** They do not qualify. Build the AC6 fixture through the real writers, especially for `reconcile.confirm`.
- **Dispatcher processes an acknowledged publication** during the wake for another cleanup. That changes a flow record and voids the run. This is safe, and the next preflight no longer shows the receipt.
- **Two rows of one thread that changed between pages** still block as contradictory. A new collection resolves it.
