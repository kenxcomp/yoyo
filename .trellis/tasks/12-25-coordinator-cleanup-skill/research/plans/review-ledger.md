# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Effective PRD**: `2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Dirty Since Step-Back**: `2` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`708c4dce3ac691311784186335fbb50841e68ad15639b556bed3d07aa07584b4`, prd=`2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`f26bb0afe8fc5d7431a76e7d6c26d817944238449c398a6ca64d7fda28b19064`, prd=`2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`01d3d70161210f88b8028393e32f49d68b9d0bce4394fd37396535db82a6f0c9`, prd=`2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`c4d452951e854212b3a91a680fd51207bf34a649052239988c641c28d19a7a2c`, prd=`2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`40a9b005d24e5732b4ea1dc63fed3661ed02bbc7b50d26e675c33127974ce1ee`, prd=`2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`
- **Round 6** (`incremental` / `incremental`): verdict=`dirty`, design=`1c41e731e5c04397216d079d6e17b19643d0e0cb1a62ecc0bc083195c7e22977`, prd=`2b83defe0ad8a9ae22f0ec0ef8d1fd4ecd8d78252747487ae98ba768385fc09d`

## Classes

### D1 [BLOCKER] — An accepted open decision or command makes the confirmed Worker archive refuse halfway through the run
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: `abandon-at-close` lets the user accept an open decision or command, which stays open until phase B. Phase A runs earlier and reuses `archive_worker`. That predicate refuses with `open_decision` or `open_command` when the item reaches any task of the Worker. The acceptance rules cover only open tasks and commands that coincide with pending grouped cleanup. They do not cover a decision on a Worker that will be cleaned, or a command on a Worker that is only waiting for archive. The Dispatcher's archive refuses for the same reason, and the Coordinator's fallback refuses again. The run halts after the cleanup has already removed worktrees and branches, although preflight and the user approved the plan. Section 8 allows abandoning open decisions (even while grouped cleanup remains) and open commands (when no grouped cleanup remains, such as archive-only Workers), and Section 14 routes cleaned Workers of closed groups to Archive only via archive_worker. However, sidebar/archive.py:51-71 and 94-107 scan open_commands(group) and open_decisions(group) across every group in repository.groups regardless of closed status, and communication/groups.py:303-348 (close_group) never marks commands or decisions terminal even with --force. As a result, a unit admitted by preflight will fail at archive_worker in Phase A (after irreversible Worker cleanup in the grouped-cleanup case), and an already force-closed group with a residual open command or decision on a cleaned task can never pass archive_worker.
- **Disposition Note**: Section 8: open items that reach a planned Worker must be resolved or the Worker retained, decided with record_failures in preflight. I-12.

### D2 [BLOCKER] — Delivered local-direct-legacy and remote-legacy Workers count as open tasks and can never enter the cleanup lane
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design assumes that a delivered task has status `completed`. Only the local-v2 flow overlay produces that status. For local-direct-legacy and remote-legacy tasks, `task.launch` stores `queued`, and `task-state`/`remote-state` keep the old status unless an optional `--status` is passed. The documented Dispatcher call does not pass it. Such a task stays open until `task.settle` confirms the cleanup, so settling is the normal way to close it. The design instead reports an open task as a blocker whose only decision is `abandon-at-close`, and it then forces the bound Worker to be retained. An idle, merged small-direct or remote Worker therefore cannot be cleaned or archived. For remote Workers, section 7 also requires a merged PR head that matches the `recorded delivery`, but these task records have no PR or head field.
- **Disposition Note**: Section 8: a finished local-direct-legacy task is planned work. Section 7: remote Workers without verified cleanup are never cleaned here.

### D3 [SHOULD_FIX] — Leftover work in closed groups and unbound version 1 records blocks retirement with no action that can clear it
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: A forced close changes the group status but leaves commands, decisions, tasks and unfinished cleanup intents open in the record. Afterwards every group command that could resolve them requires an active group. The design still inspects these items in closed groups and gives them `fix-only` or `abandon-at-close`. The first cannot be fixed. The second means `Close with a reason`, but the group is already closed and close is an idempotent no-op. The skill creates this state itself: after its own forced close, a halt in phase C or D leads to a new preflight that reports the same items again. An unbound version 1 record has a similar problem, because no command discards it.
- **Disposition Note**: Section 8: acknowledge decision for closed-group leftovers and unbound version 1 records. I-13.

### D4 [SHOULD_FIX] — Ignored .tmp contents block the cleanup step that is responsible for removing them
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Preflight blocks on any `.tmp/` content, even when Git ignores it. `$t3-task-cleanup` Step 1 exists to review and delete exactly these files one by one, and to keep and report unknown ones. The design offers only `retain` for a dirty Worker worktree, which leaves the Worker uncleaned. A finished Worker with ordinary task scratch files therefore needs manual cleanup before the automated cleanup may start. The same rule after cleanup would halt the run when task cleanup correctly preserves an unattributed file in `.tmp/`.
- **Disposition Note**: Section 6: ignored .tmp files are listed and left to task cleanup.

### D5 [SHOULD_FIX] — A task.settle command ID derived only from plan, group and task can replay a rejected command after a new confirmation
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The command ID comes from plan, group and task, and the plan digest leaves out timestamps. If the Dispatcher rejects a `task.settle` before it freezes an intent, the user can fix the cause and confirm a plan whose digest is unchanged. Submitting the same ID and content then returns the old terminal command without a wake. Step 3 is satisfied at once, but step 4 never finds a settled intent, so every retry halts.
- **Disposition Note**: Add a guard that a command ID is reused only within one stored confirmation, and cover it with the rejected-then-confirmed-again test described in `verification`.

### D6 [BLOCKER] **[RECURRING]** — Group close can abandon work that the user never accepted
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The record comparison covers notifications and other writes to the group slot. The independent grouped flow writer changes the task's stage, request and run without changing that slot or its open task ID set. Phase B now rereads receipts only, and a new flow binding need not create a receipt.
- **Rounds Seen**: 1, 2, 3, 4, 5, 6
- **Pattern**: The planner checks the confirmation before calling the writer, but the writer closes unconditionally with respect to the confirmed snapshot. A Dispatcher can publish a decision after the final read. A normal close can then supersede its notification, and a forced close can also absorb newly opened commands and tasks. The post-close halt leaves the group closed and its bind key removed.
- **Disposition Note**: Section 11 phase B: the close digest covers the stored group record and the complete flow record of every local-v2 task, reread under the existing group-to-task lock order. All grouped flow writers hold the group lock. Unreadable flow records refuse the close.
- **Codified**: `I-6` | guard=`test_retirement_flow: forced close with an accepted open local-v2 task whose stage or run changed after the read leaves the group active with bind key and outbox`

### D7 [BLOCKER] **[RECURRING]** — Dispatcher command completion cannot establish the archive outcome
- **Status**: `disposed` | **Disposition**: `rejected`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The end condition fixes indefinite tidy deferral but creates an archive path during the interval between command completion and the Coordinator's post-cleanup check. The ledger covered whether tidy can archive eventually. The caller evidence shows that tidy can archive before the retirement gate runs.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The existing Dispatcher completes the command regardless of its archive outcome. A terminal command and an unarchived Worker therefore permit the planner to retry an archive that actually failed. If the Dispatcher archived a Worker and stopped before its post-read, a later run-count check detects the cancelled message but supplies only a halt, leaving the Worker archived.
- **Disposition Note**: No reservation beyond the open command. Evidence: references/sidebar.md section 6 runs tidy only on the user's request and after the user agrees to the plan; sidebar/tidy.py and archive-worker use the same record and host predicate; PRD R4.3 accepts a Worker that someone else archived. With the D8 input check a settled receipt proves that cleanup ran on the compared inputs. Archive changes no file and is reversible, and next still compares HEAD and halts. A reservation would make sidebar depend on retirement state and could block tidy after a halt, which was the round 3 defect.
- **Codified**: `I-14` | guard=`test_retirement_flow: archive_deferred while the command is open; a tidy archive after it is accepted with unchanged HEAD and halts with changed HEAD`

### D8 [BLOCKER] **[RECURRING]** — The grouped cleanup wake leaves the confirmed preconditions behind
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The added Worker check protects the inputs it hashes. It does not bind those inputs to the exact snapshot accepted by next or bind the actual deletion inventory to that snapshot. The cleanup skill explicitly authorizes inventory sources beyond the persisted manifest.
- **Rounds Seen**: 1, 2, 3, 4, 5, 6
- **Pattern**: The Coordinator revalidates before submitting the command and waits while the Dispatcher and Worker act asynchronously. The frozen cleanup message binds a task and worktree, but carries no confirmed HEAD or resource baseline. A new commit, dirty checkout, or unrelated command arriving after submission can precede cleanup. The Coordinator's later HEAD and tree checks occur after resource removal and possibly archive. The remote path is weaker because a matching historical delivery SHA proves nothing about the current remote tip.
- **Disposition Note**: Section 11: the digest is built from the same snapshot that next compared, without another read. A cleanup with this digest removes only resources of the compared manifest. Items known only from the thread stay and are reported.
- **Codified**: `I-15` | guard=`test_retirement_flow: a file created between comparison and submit, and a build output known only from the thread, stay in place in both lanes; other input changes after submit delete nothing`

### D9 [SHOULD_FIX] — Preflight lacks an inventory of the worktrees that cleanup may remove
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design validates recorded checkout paths and runs the parent checkout's readiness gate, but leaves ignored-file attribution to task cleanup and omits the child worktree manifest from the dry-run contract. An otherwise clean Worker can have a replay checkout with an unseen commit or a child checkout containing ignored user files. Earlier Workers can already be retired when the task-local cleanup first discovers the condition.
- **Disposition Note**: Section 6 step 3: child worktree inventory with child_mismatch and child_dirty.

### D10 [BLOCKER] — Patch equivalence can classify materially different code as merged
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The local rebase and squash paths treat whitespace-insensitive Git patch matches as sufficient merge proof. Adding an indented Python call and adding the same call outside its conditional block can produce the same patch ID. The planner can therefore admit cleanup for an unmerged task change.
- **Disposition Note**: Section 7: patch IDs and git cherry removed. Exact mode and blob comparison instead. Reproduced locally with an indentation-only difference.

### D11 [SHOULD_FIX] **[RECURRING]** — An archived Worker can satisfy phase A without cleanup proof
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The earlier disposition evaluates known resources by intended end state. The new no-state branch admits the Worker without that evaluation even though task cleanup explicitly supports a thread-record inventory for stateless tasks. AC7 avoids a duplicate archive call and does not establish cleanup completion.
- **Rounds Seen**: 1, 2, 3, 5
- **Pattern**: The design treats a clean, merged checkout and an existing host archive as completion even when the cleanup receipt is missing. A user can archive a delivered Worker while its child worktrees and other task resources remain. The planner then closes the group, which removes the normal grouped cleanup path.
- **Disposition Note**: Section 8: an archived Worker without receipt and workflow state gives archived_cleanup_unknown. It is recorded as already-archived and needs an explicit retain or a cleanup.
- **Codified**: `I-6` | guard=`test_retirement_unit: archived stateless Worker without receipt blocks until retained and causes no archive call`

### D12 [SHOULD_FIX] **[RECURRING]** — An unchanged read cannot determine whether an issued action is still in flight
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The ledger serializes publication of a next action, then releases its lock while the caller executes independently. Recovery may reissue an action based solely on an unchanged observation. A second caller can read before the first caller acts, reissue the operation, and race the original caller. For a direct send without proven deduplication, the design instead halts in the indistinguishable case where the first caller died before sending, leaving a confirmed run unable to resume.
- **Disposition Note**: Section 12: the issuing Coordinator run decides. Same run halts, a later run requires the issuing run to be terminal. Direct send has a defined resend.
- **Codified**: `I-5` | guard=`test_retirement_flow: two concurrent next calls issue one action; an unchanged target halts in the issuing run and is reissued once only after that run is terminal`

### D13 [SHOULD_FIX] — Missing same-group rotation evidence is classified as carry-over
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design derives the carry-over boundary from the epoch, then treats a missing init item in the same-group suffix as ordinary carry-over. Under the current writer, a successful initial bind or rotation publishes the matching init in the same transaction. Missing corroboration for the suffix is incomplete evidence for a required Dispatcher, and treating it as clean can silently leave that Dispatcher behind.
- **Disposition Note**: Section 5: a missing init item inside the suffix is record_contradiction. Outbox items are never removed by any writer.

### D14 [BLOCKER] — Section 6 evidence contract omits Worker messages, Phase D Coordinator messages, and complete child-thread listing data
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 6 defines only five evidence sources (Thread read metadata, Listing filtered immediately to owned IDs, PR read, Scheduled tasks, and Coordinator messages explicitly restricted to confirm) and omits pagination completeness rules. Three execution and safety gates in Sections 8, 11, and 12 depend on data excluded by this contract: (1) Direct-lane steps 3 and 5 must scan Worker thread messages for the cleanup marker and parse the final-reply JSON receipt, yet Worker messages are absent from Section 4/6 (t3 thread show returns messages: [] in sidebar-host.json:22) and the design does not state how the Coordinator resumes if the Worker replies only in-thread instead of waking it; (2) Phase D's no-send_to_user fallback and Section 12 summary recovery require verifying that the full summary was delivered and followed by explicit user continuation before unpin/self-archive, yet Coordinator messages are barred from next; (3) Coordinator busy checks for live delegated children cannot work if listing rows are filtered to owned IDs at once and parsed with sidebar/observations.py ROW_FIELDS (which drops parentThreadId) without requiring complete paginated listings.
- **Disposition Note**: Section 6: Worker messages, phase D Coordinator messages, complete listings and parent threads added.

### D15 [BLOCKER] **[RECURRING]** — Plan digest, Phase B refresh drift rules, and Coordinator busy predicate fail under normal run transitions
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The added resource exception covers the grouped path only. The direct lane explicitly requires the cleaned-up state and verified resource removals before its next mutation, so the normal direct transition still needs an explicit allowance.
- **Rounds Seen**: 1, 4, 6
- **Pattern**: Three run-state rules conflict with real execution transitions: (1) confirm runs in Turn 2 on fresh evidence D and rebuilds the plan digest to match preflight from Turn 1, but Section 9 line 206 only excludes timestamps, titles, and free disk space from the digest—including the Coordinator's own activeRunId/latestRunId/runCount causes every Turn 2 confirm to mismatch Turn 1's digest; (2) completing the final Phase A task.settle command can enqueue a threshold dispatcher.refresh (communication/group_commands.py:265-268) that runs and claims after Phase A ends while next waits in Phase B step 5, mutating Dispatcher runCount/latestRunId/settled and group completedOpsSinceRefresh/refreshSeq/outbox, yet Section 9 line 221 only allows Dispatcher runs during phase A; (3) Section 8 line 191 unconditionally blocks when latestRunId != activeRunId on the Coordinator, which falsely blocks an idle Coordinator (activeRunId == None while latestRunId is the last completed run).
- **Disposition Note**: Section 9: one rule for the result of the outstanding cleanup covers both lanes, limited to the single run, its verified receipt, stage cleaned-up and the resources of the compared manifest.
- **Codified**: `I-3` | guard=`test_retirement_flow: a direct Worker with a removed child worktree reaches archive under one confirmation; a second run or an unlisted change voids it`

### D16 [BLOCKER] — Unarchived cleaned Worker with cancelled queued run (runCount > ordinal) is omitted from preflight
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: sidebar/archive.py:139-142 only emits newer_run for runCount > ordinal(cleanupRunId) when already_archived is true. When an earlier Dispatcher or tidy archive cancelled a queued message and then ran unarchive, the Worker is left archived=false, cleanupIntent.settled=true, latestRunId==cleanupRunId, and runCount > ordinal(cleanupRunId). Section 11 Archive step 2 catches this during execution, but Section 8 Preflight only checks archived_with_newer_run on archived subjects and Section 11 line 241 routes settled Workers with later work to re-cleanup under a new commandId. Consequently, preflight either admits the Worker to archive-only and halts mid-execution after mutating earlier Workers (violating all-or-nothing preflight admission), or schedules a new cleanup run that increments runCount and overwrites cleanupRunId, silently destroying the lost-message trace.
- **Disposition Note**: Section 8: lost_message for archived and unarchived Workers.

### D17 [SHOULD_FIX] **[RECURRING]** — Worktree path validation contradicts records.open_work drift probing and missing-worktree handling
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The previous snapshot excluded missing paths from worktree reads. The new missing-path exception assumes the direct helper's is_dir check covers the breaker path. The wake-debt call at stop_debt.py:246-248 and the unguarded subprocess at lines 23-26 disprove that assumption.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Section 6 item 1 requires validating that every recorded local worktree resolves to a registered worktree of this Git common directory before calling records.open_work (failing with worktree_foreign otherwise), and item 4 then calls records.open_work. Two bugs follow from the actual code: (1) sidebar/records.py:403-424 couples commands, decisions, tasks, leftovers, refreshes, and receipt validation with _drift_work -> communication/drift.py:243-270 -> compute_task_drift (drift.py:138-146), which runs git -C directly against every local-v2 task's recorded path. Calling open_work when any task has worktree_foreign still probes the foreign repo (violating Locked Decision 1), while skipping open_work drops the group's other blockers (violating R2.2); (2) a removed local worktree no longer exists on disk and may no longer be registered in git worktree list, so treating any unregistered path as worktree_foreign (fix-only) contradicts Section 14 lines 343-344 (already-reclaimed when cleaned, retainable blocker when uncleaned).
- **Disposition Note**: Section 6 step 5: missing and foreign paths both go into the skip set, with separate preflight results.
- **Codified**: `I-3` | guard=`test_retirement_flow: missing and foreign path with a Worker breaker marker cause no Git command at that path, receipts and outbox still reported`

### D18 [SHOULD_FIX] — Merge proof and task.settle inputs rely on fields absent from v1, local-direct-legacy, and remote-legacy records
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 7 assumes every Worker has a recorded target branch and (for remote Workers) a recorded delivery SHA and PR URL on disk, and Section 11 assumes every active grouped task has a bound worktreePath for task.settle. Real records lack these fields in three cases: (1) communication/delivery.py:113-119 writes targetRef only on version 2 grouped records; version 1 flow records store only base (an original commit SHA) and branch, while targetBranch lives only in t3-workflow-state.json (absent on direct:true small-direct v1 tasks); (2) communication/group_receipts.py:384-410 (set_remote_task_state) and group_commands.py:200-204 never persist prUrl or delivered headSha on remote-legacy or local-direct-legacy task entries—those exist only optionally in group.notifications milestones or pr.merge commands; (3) group_cli.py:174 makes --worktree optional on remote-state, whereas task.settle (group_commands.py:183-184) fails closed if neither bound worktreePath nor payload.worktreePath is supplied.
- **Disposition Note**: Section 7: target ladder and exact branch PR query. Remote cleanup removed.

### D19 [SHOULD_FIX] — Reusing autonomous_audit/sessions.py _slots breaks fail-closed symlink/isolation checks, and standalone default.json disable is a no-op
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 3 proposes exposing autonomous_audit/sessions.py's _slots reader, and Section 11 Phase B step 2 invokes t3-autonomous-state.sh disable with the exact version 1 Coordinator ID. Three real code behaviors conflict with this: (1) autonomous_audit/sessions.py:70-89 (_read) catches errno.ELOOP and returns None (treating a symlink as absent) and omits UID/permission checks; (2) _slots (lines 92-108) scans every file in groups/ and sessions/ across the entire project, so treating unreadable files as blockers leaks damage from unrelated Coordinators (violating AC2) while ignoring them masks damage to owned sessions (violating R2.3); (3) scripts/t3-autonomous-state.sh:314-334 and 2068-2075 store standalone sessions enabled without --coordinator at sessions/default.json, so running disable --coordinator <T> resolves sessions/<sanitize_coord_key(T)>.json, finds no file, and exits 0 with IDEMPOTENT_NOOP=1 without disabling default.json.
- **Disposition Note**: Section 6 step 6: exact session paths with read_private_json. sessions.py stays unchanged. default.json handled in phase B.

### D20 [SHOULD_FIX] **[RECURRING]** — Multi-task Worker subjects fail mid-execution under per-task Phase A archival and mixed active/closed lanes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 5 deduplicates a Worker referenced by multiple owned tasks into one subject, but Section 11 Phase A processes cleanup and archival per task and halts on any archive failure. In sidebar/archive.py:98-100, record_failures calls cleanup_failures on every Use referencing the Worker across the repository. If Worker W owns two uncleaned active tasks T1 and T2, archiving after T1 fails with task_open/cleanup_unconfirmed for T2 and halts before T2 is cleaned; after both settle, archive_worker also requires passing the task whose cleanupRunId is the latest run (otherwise read_failures fails with newer_run at sidebar/archive.py:169-172). Moreover, if W is referenced by both an active-group task and an uncleaned closed-group task, I-2 forbids mutating the closed group record so archive_worker can never pass cleanup_failures for the closed-group task.
- **Disposition Note**: Section 5 mixed_cleanup_lanes, section 11 step 7 subject-level sequence.
- **Codified**: `I-12` | guard=`test_retirement_flow: a Worker with two active tasks is cleaned twice and archived once with the latest cleanup run; mixed lanes block in preflight`

## Implementation checks

- [ ] D17 [SHOULD_FIX] {"entrypoint":"plugins/t3-workflow/sidebar/records.py:open_work and plugins/t3-workflow/communication/drift.py:compute_group_drift via `python3 -B -m unittest discover -s plugins/t3-workflow/tests`","expected":"Zero `subprocess.run` calls reference the foreign worktree path; `open_work` returns both `unconsumed_publication_receipt` and `unacked_outbox_lead`; calling `open_work` without the skip set preserves existing behavior.","invariant":"Calling `records.open_work` or `drift.compute_group_drift` with a task in the skip-worktree set executes zero Git or workflow-state reads in that task's worktree—even when a worker Stop-breaker marker exists—while still reporting all group outbox drift and actionable task receipts.","scenario":"Create an active group with a local-v2 task whose recorded `worktreePath` points to a separate foreign Git repository, seed an unconsumed `pub-*` receipt, a pending lead outbox item, and a `drift-<gid>-worker-*.json` Stop-breaker marker for that task, then call `records.open_work` with that task in the skip-worktree set while intercepting `subprocess.run`."}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"scripts/t3-coordinator-cleanup.py preflight through sidebar.records.open_work, with the existing sidebar open_work caller exercised as the compatibility control","expected":"The path blocker, actionable receipt and milestone all appear. The observed Git and workflow-state reads contain no rejected checkout. No mutation is returned, and ordinary sidebar behavior is preserved.","invariant":"Preflight can classify owned records, receipts and outbox entries without opening or running Git in a rejected checkout, including through Worker debt evaluation.","scenario":"Create an active local-v2 task that names an existing checkout in a different repository. Add its Worker breaker marker, a valid actionable publication receipt and a pending group milestone. Repeat with a missing checkout."}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"scripts/t3-coordinator-cleanup.py preflight, through sidebar.records.open_work","expected":"The result contains worktree_foreign and the unconsumed receipt, and the recorded subprocess calls contain no command that targets the foreign path.","invariant":"A task whose recorded worktree is foreign causes no Git or workflow-state read at that path, and all its records and receipts are still reported.","scenario":"An active local-v2 task records a worktree in another repository, has an unconsumed publication receipt, and has a hook-state Worker breaker marker whose debt keys match a live debt."}
- [ ] D5 [SHOULD_FIX] {"entrypoint":"scripts/t3-coordinator-cleanup.py confirm and next, with the returned arguments executed through scripts/t3-flow.py group submit and group complete","expected":"The second confirmation returns a different command ID, and submit creates a new queued command with a pending wake. The crash replay returns the original ID and creates no second command.","invariant":"Replays within one confirmation reuse one command ID. A new confirmation after a rejected task.settle issues a new command ID and wakes the Dispatcher.","scenario":"Confirm a plan, submit its task.settle, complete it as rejected before freeze-cleanup, restore the same clean facts, run preflight and confirm again, then call next. Separately, repeat next after a crash within one confirmation."}
- [ ] D7 [BLOCKER] {"entrypoint":"plugins/t3-workflow/scripts/t3-sidebar.py archive-worker and plugins/t3-workflow/scripts/t3-coordinator-cleanup.py next via `python3 -B -m unittest discover -s plugins/t3-workflow/tests`","expected":"(1) Open `task.settle` returns `calls: []` with `archive_deferred`, and completed `task.settle` returns the normal `archive` call; (2) `next --result refused` stores `refused` and halts, and the later run also halts with zero archive calls; (3) the crash recovery run with no recorded answer reissues the archive call once.","invariant":"`t3-sidebar.py archive-worker` returns `archive_deferred` while `task.settle` with `archiveBy: 'lead'` is open and allows `tidy`/`archive-worker` once `task.settle` is terminal; a Coordinator archive refusal recorded via `next --result refused` is final across later runs under the same confirmation, whereas an interrupted call without an answer reissues once after the issuing run is terminal.","scenario":"(1) Run `t3-sidebar.py archive-worker` on a settled `task.settle` with `archiveBy: 'lead'` before and after `group complete`; (2) issue Coordinator archive via `next`, call `next --result refused` with unchanged host state, then invoke `next` again from a new Coordinator run; (3) separately crash after issuing archive without calling `--result`, mark the issuing run terminal, and invoke `next` from a new Coordinator run."}
