# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Effective PRD**: `eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Dirty Since Step-Back**: `2` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`cec60b5bc6e280df70af52b1ee61e5b988eb770936131ee39df41c59e606179a`, prd=`eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`91fa27a959835c69e9708d1fe87fc52712db8fcd0561ca4f294dc0da9e111dc1`, prd=`eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`f24b9c73c7784f37bcfb7e1b3b9526f467fa016c1d24cc4dcd9391127fdcd23f`, prd=`eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`d3e7eecfd6bb8210b1c1217dceaa4a8ba37e4e4295b85b948a2fd34d4d3e96ec`, prd=`eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`b46419760b9b7f378bd2877808c2848e6c8a4f9d8b9eb93311c18d10f2869778`, prd=`eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`
- **Round 6** (`incremental` / `incremental`): verdict=`dirty`, design=`96063c2cdb601abd61d02274f0632dbd29eb46ba4fe4a0b104d782535a901c22`, prd=`eecae2def18c7e9bbf2aff0c6de761526a3021e818408659619565ed13b4f585`

## Classes

### D1 [BLOCKER] — Historical settled-task qualification omits cleanup verification and post-cleanup activity
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 5.1 qualifies a task for historical leftover relaxation using only raw status == 'settled', cleanupIntent.settled is True, no pendingGroupConvergence, and empty use.leftovers(). It omits archive.cleanup_failures(use) (which checks cleanup_unconfirmed for missing cleanupRunId and binding_mismatch for mismatched task/Worker bindings) and WorkerView.uncleaned (which marks a task unclean when the Worker ran again after cleanupRunId or when a remote-legacy task lacks a dispatcher-verified cleanup receipt). A settled task whose Worker later performed new uncleaned work (producing a fresh pub-* receipt, open decision, or held command), or whose cleanup binding/run/receipt is unverified, still qualifies under Section 5.1 and has its active-group blockers relaxed instead of staying blocked, violating PRD R5 and Non-Goals.
- **Disposition Note**: Section 5.1 and I-1 now also require empty archive.cleanup_failures(use) and that the Worker does not list the task in view.uncleaned. AC7 names the four negative cases.

### D2 [BLOCKER] — The confirmed-run exception for settlement closures hides changes that the run did not make
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 6 specifies that _group_changes ignores a settlement-closed command or decision when 'its baseline value was held or open, or it did not exist yet.' While a Dispatcher may legitimately raise a new decision during a cleanup that the same settlement then closes, no legitimate retirement action ever submits a command outside expected_commands. Applying 'or it did not exist yet' to commands allows an unauthorized foreign command submitted after confirmation (for example by an enabled patrol or concurrent caller) that enters held and is subsequently closed by settle_cleanup to pass _group_changes silently instead of halting with confirmation_void, violating PRD R7. In addition, _group_facts stores commands as [op, status], so ignoring a command transition without checking unchanged op and that the closing retire-* command actually exists in live_group['commands'] weakens confirmation integrity. | The proposed exception checks the final settlement tag, task, and coarse prior status. The baseline cannot distinguish changes to other fields on the same record, and the existing expected-command set includes hypothetical commands that the confirmation has never issued.
- **Disposition Note**: Section 6 and I-15: no exception for commands at all. preflight._item and _receipts block a held command or publication of an uncleaned task without a decision, so the exception was not needed for them. Only a decision may change, from open or absent to superseded, with the settle command that this confirmation derives for its own task and a cleanupIntent that names the same command and is settled, which proves that it was issued.

### D3 [BLOCKER] — An accepted leftover can clear worker_reached for a Worker or blocker that the acceptance does not cover
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 5.2 clears open_command and open_decision in _reached and phases.archive_failures whenever every reaching item qualifies and is accepted, creating two authorization gaps against sidebar/archive.py and retirement/plan.py. First, Decision.__init__ passes the caller's raw wanted set into Evaluation; if _reached checks task qualification plus membership in wanted rather than whether the blocker was actually offered a decision in self.found, passing --accept open_command:<gid>/<old_epoch_cid> while another task needs cleanup (where Section 5.1 makes the command fix-only with decisions: []) falsely suppresses worker_reached. Second, _command_reaches matches a command to a Worker either via (groupId, command['taskId']) in tasks OR via _names(frozen, thread) on the frozen command envelope; if a held command of settled task-1 (Worker W1) mentions Worker W2 in its frozen envelope, accepting open_command:<gid>/<cid> would also waive open_command reachability and archive_failures on W2 even though W2 does not own task-1. | The archive filter qualifies the reaching item and matches its accepted group and item ID. It does not require that the qualified task belongs to the Worker being archived. The existing reachability predicate intentionally also follows references in frozen commands.
- **Disposition Note**: Section 5.2 and I-8: a waiver needs the item's own task to be one of the Worker's tasks, full qualification, and an acceptance that a blocker really offered. Envelope-only references to another Worker keep worker_reached. Settlement ownership stays the command's taskId, because authorize_command checks only this field and the task is over, so the closed command could not run for any Worker.

### D4 [BLOCKER] **[RECURRING]** — Dispatcher epoch equality cannot govern safe abandonment during another cleanup
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The epoch and timestamp proxies are gone. The replacement rule still assumes every covered hold can only be rejected. On the baseline a held reconcile.confirm claimed in the current epoch can authorize reconciliation. A crash after the flow commit leaves it held with pendingGroupConvergence. A separately prepared task.settle can finish, and section 4.1 correctly preserves the convergence-owned command. The resulting command matches section 4.5, yet resume-convergence completes it. Applying the blanket rule to recovery would strand already committed flow changes.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The design uses bulk-claim eligibility as a proxy for whether accepted work can run. This denies acceptance to an older-epoch hold even when the pending cleanup does not use it. It also leaves a same-epoch hold explicitly claimable and executable after the user has accepted abandonment.
- **Disposition Note**: Section 4.5: an unfinished convergence keeps exclusive ownership of its confirmation command. Only its recovery completes it, with the actions that were already committed. All gates and the generic completion stay closed, and freeze-cleanup points to the recovery. The predicate itself is unchanged.
- **Codified**: `I-14` | guard=`CLI crash recovery: held reconcile.confirm with a committed pendingGroupConvergence, its task settled by a separate cleanup. Claim, permit, authorize, freeze-cleanup and every generic complete status refuse it, preflight does not offer it, and resume-convergence completes it exactly once.`

### D5 [BLOCKER] — Forward settlement can suppress a publication still owned by a pending check
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Forward settlement excludes records reserved by pendingGroupConvergence but omits the earlier pendingContinuationCheck state. That state can own the same actionable publication before a convergence exists. Historical qualification recognizes the marker, while the proposed writer can suppress the receipt that would clear it.
- **Disposition Note**: Section 4.1, 4.2 and I-6: a pendingContinuationCheck that waits for a pub receipt being closed is removed in the same atomic write and kept as continuationCheck in the audit entry. Checks for cont and result receipts stay.

### D6 [SHOULD_FIX] **[RECURRING]** — Queued publication wakes bypass the proposed settlement disposition
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The proposal moves listing and replay readers to the new classification but leaves direct reconciliation available for any sufficiently verified receipt. Ordinary Dispatcher handling of an already queued publication wake uses that same direct path, with no boundary between automatic processing and an intentional override.
- **Disposition Note**: Section 4.4: reconcile by receipt ID answers duplicate with kind superseded_by_settlement in the read-only phase and under the group lock, after the flow disposition. The former explicit override is removed. Codified when the plan was written.
- **Codified**: `I-12` | guard=`Settle a task with an unconsumed publication, then replay its queued wake through group reconcile --receipt-id: duplicate with kind superseded_by_settlement, no milestone, and unchanged group, flow and receipt files.`

### D7 [BLOCKER] **[RECURRING]** — The child query can miss a working child that previously blocked retirement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The revision preserves forced archive and schedule recovery. It also leaves the separate wake_unsent path ahead of the comparison. After a command is submitted but before its wake is delivered, next can instruct the Coordinator to forward the wake and acknowledge it while the issuing run is still active.
- **Rounds Seen**: 1, 2, 3, 4, 5, 6
- **Pattern**: Retirement relies on a status-filtered offset scan to establish cross-project child coverage. The baseline busy predicate also checks waiting-for-input and background work independently of status. Even for a queried status, a row can shift behind the cursor during pagination, leaving no independent read to detect its omission.
- **Disposition Note**: Reassessed after three revision-induced findings: every variant that stops an older run must know all paths by which that run can act. The stop is removed. An active run without plan.disclosed keeps the full listing and the count rule that it was confirmed with (3.3), so no consent is missing, and wake_unsent, archive recovery and schedule recovery stay exactly as they are. A fresh confirmation would also derive a new command ID, so resuming a submitted command under it would be a new mechanism.
- **Codified**: `I-11` | guard=`CLI test with a ledger without plan.disclosed: requests ask for *, different totals give evidence_missing that is not final, an idle child with background work in another project is seen, and the run goes through wake_unsent and an archive race unchanged. The next confirmation uses project listings.`

### D8 [BLOCKER] **[RECURRING]** — The pagination rules accept a collection with a missing interior page
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new arithmetic can identify the start of a nonempty terminal page. It still cannot establish adjacency for an empty terminal page after the result set shrinks.
- **Rounds Seen**: 1, 2
- **Pattern**: A page's nextCursor describes the subsequent request. It does not identify the request that produced the page. Comparing outgoing cursors therefore cannot prove that the supplied pages are adjacent.
- **Disposition Note**: Section 3.5: an empty last page is accepted only as the only page with total 0. In every other case it is evidence_missing and a new collection resolves it. A last page with rows proves its own offset.
- **Codified**: `I-10` | guard=`listing collections with a dropped first, middle, second-to-last page or a page before an empty last page give evidence_missing through collect and preflight`

### D9 [SHOULD_FIX] — Decimal-only cursor rule in Section 3.6 conflicts with existing pending-cursor tests and PRD AC4
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 3.6 requires every cursor to be a non-negative integer or canonical decimal text and maps any other cursor text to evidence_invalid. Two existing tests pass non-decimal pending cursors on the final page and assert evidence_missing: tests/test_retirement_plan_unit.py:345-346 ('nextCursor': 'more') and tests/test_retirement_recovery.py:258-261 ('nextCursor': 'still-more'). Neither test is listed in Section 9's changed-expectations table, and PRD AC4 requires pending cursors to keep their present blocker code (evidence_missing). Validating cursor format as canonical decimal before checking pages[-1]['nextCursor'] is not None turns both existing tests into evidence_invalid regressions.
- **Disposition Note**: Section 3.5 states the order of the checks. A pending cursor on the last page stays evidence_missing, also for an opaque text. The two named tests and the single-page total tests stay unchanged and are listed as such.

### D10 [SHOULD_FIX] — The listing set follows recorded projects and has no recovery when a record, project ID or merged view is wrong
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Three gaps in Bug 2's project-scoping design violate PRD R2's fail-closed and no-dead-end guarantees: (1) Section 3.1 maps local-direct-legacy and non-shared-legacy Workers unconditionally to group['project'], even though set_remote_task_state (communication/group_receipts.py:391-415) permits non-local environmentId on local-direct-legacy tasks and Use.__post_init__ (sidebar/records.py:155-158) binds them on that remote environment, causing a local project ID to be queried on a linked environment instead of falling back to '*'. Also, a version 1 Coordinator with only unbound v1 flow records (retirement/scope.py:124-131) is not accounted for in Section 3.1. (2) Section 3.3 accepts absent or null projectId in _read_thread but explicitly leaves an unlisted thread with no projectId permanently stuck at evidence_missing, creating the permanent dead end prohibited by PRD R2. (3) Section 3.5 describes Unit.rows(environment) as a cached accessor that detects conflicting rows across two listings as evidence_invalid, without specifying that the union must run eagerly inside Unit._cross_check and attach the problem via Evidence.problem to an existing requested listing ID so execute._load (retirement/execute.py:129-130) always observes it. | Supplemental discovery depends on a usable project ID in the independent read. The design accepts reads with that field absent or null, yet gives collectors no recovery path when such a thread is absent from the recorded project's listing. | The design treats every recorded project ID as a mandatory listing request and only ever adds projects. The follow-up of section 3.3 adds a listing for the real project of a thread but never drops the recorded one. The host rejects a listing for an unknown project, so that request can never get a result, and there is no fallback to `*`. The baseline does not depend on recorded project IDs, because it always lists all projects.
- **Disposition Note**: Section 3.1: records give only the first guess, and the thread reads decide. A recorded project without an owned thread is dropped, a thread without projectId switches the environment to the all-project listing, linked undeclared Workers count as unknown, and unbound version 1 records are used. Section 3.4: the merged view is built eagerly in _cross_check and reports conflicts against a requested listing.

### D11 [SHOULD_FIX] **[RECURRING]** — Settlement does not define an absent, busy or lock-less flow record, or a publication without a stored digest
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 4.3 step 2 instructs settle_cleanup to read a local-v2 task's flow record under the task lock with write=False, failing on lock busy and deferring all leftover closures on a damaged flow record. In communication/store.py:17-37, transaction(..., write=False) opens t3-flow-v1/<key>.lock with os.O_RDONLY (no O_CREAT) and requires t3-flow-v1/ to exist. Thus, for a valid local-v2 task that positively has no flow file yet (or a fixture with a flow JSON and no .lock file), transaction(..., write=False) raises FileNotFoundError or ValueError('missing or unsafe dispatch directory'). Catching exceptions as 'Flow record damaged' would falsely defer leftover closures for flow-less local-v2 tasks or conflate ValueError('dispatch busy, reconcile after the active operation') with flow damage. Separately, Section 4.1 requires matching receipt ID and payloadDigest on pub-* receipts without specifying the canonical_payload_digest(data) fallback required for valid pub-* sidecars that omit payloadDigest (accepted by validate_receipt_shape at continuation.py:332-337 and used in test_retirement_shared.py:103-106). | Section 4.3 gives a busy task lock and a damaged flow record opposite outcomes and does not mention a missing record. The named reader, flow_store.transaction with write=False, raises a plain ValueError for a busy lock, for a wrong scope and for a missing dispatch directory. It raises FileNotFoundError when the lock file is missing. A direct implementation either makes settle_cleanup fail where it succeeds today, or treats absence as damage and leaves the leftovers open against AC5.
- **Disposition Note**: Section 4.3: absent record closes everything, an absent lock file means that nobody holds it, a busy lock has its own error class and fails without a write, and only a damaged record defers. Section 4.1: one digest helper for receipts without payloadDigest. The reviewed implementation check stays required. Codified when the plan was written.
- **Codified**: `I-5` | guard=`settle-cleanup --confirm-organized for a local-v2 task with the flow directory, record or lock file absent, with a held lock and with a damaged record. Every outcome is one atomic replacement or a byte-identical group record, and a replay changes nothing.`

### D12 [SHOULD_FIX] — The new mustInclude text breaks an exact assertion and the contract text, and the plan names neither
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 3.4 adds idle_children_in_other_projects to both dryRun.notChecked and mustInclude for project-scoped environments. However, tests/test_retirement_plan_unit.py:782-805 (test_the_texts_that_the_user_must_see) runs against a project-scoped group and asserts exact set equality on shown['mustInclude']. Section 9 lists test_retirement_flow.py:140 for notChecked but omits test_retirement_plan_unit.py:799-805, violating PRD AC8 ('A changed expectation must follow from a locked decision and be named in the plan'). Additionally, references/coordinator-cleanup.md:53-57 defines mustInclude strictly as code, thread links, actions, stays, and accepted blockers (excluding notChecked entries such as other_repositories), so adding a notChecked entry to mustInclude also changes the section 1 contract. | Section 3.4 adds `idle_children_in_other_projects` to mustInclude for every project-scoped environment, which is the normal case. Section 9 lists only the notChecked assertion. The unit test for the texts that the user must see compares the complete set for equality in a project-scoped fixture, so it fails.
- **Disposition Note**: The text stays in mustInclude because it is the explicit consent for D7. Section 9 names the assertion as changed, and section 7 includes the contract section 1 of references/coordinator-cleanup.md.

### D13 [BLOCKER] **[RECURRING]** — A publication leftover of a settled task becomes an undecidable group_drift when the worktree HEAD has moved
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Two readers classify the same pub-* receipt with different inputs. For a settled task, compute_task_drift deliberately reads no worktree HEAD or PR URL, so an unsettled publication is always `actionable`. preflight.open_receipts passes the HEAD and PR URL of the kept worktree, so a publication for an older HEAD is `superseded_stale` and is not listed. _drift suppresses the drift row only when the same (code, task) pair is in `listed`. It therefore reports `group_drift`, whose catalog decision is None. The design moves both readers to one shared function but leaves their differing inputs unchanged. I-12 (same function) therefore does not give the same answer, and section 5.1 offers `acknowledge` only for a listed `receipt_unconsumed`.
- **Disposition Note**: Sections 4.1, 5.1 and I-12: for a settled task, settlement, drift and open_receipts classify a publication without HEAD and PR URL, in active and closed groups. AC6 contains a publication for an older commit. Codified when the plan was written.
- **Codified**: `I-12` | guard=`Settled task with a kept worktree whose HEAD has moved past an unconsumed publication: preflight shows one receipt_unconsumed with the decision acknowledge and no group_drift, in an active and in a closed group.`

### D14 [SHOULD_FIX] **[RECURRING]** — The publication stamp trusts a stored digest that the sidecar reader does not verify
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `revision_induced` — The revised invariant specifies the raw sidecar. The implementation proof must cover the intersection of the two AC5 cases: direct reconciliation of a settled publication whose unchanged sidecar omits payloadDigest. The existing reconciliation path adds the missing field in memory before reaching either check.
- **Rounds Seen**: 2, 3
- **Pattern**: A sidecar can remain structurally valid after a change to its publication HEAD or PR URL. Matching the receipt ID and the unchanged embedded payloadDigest then suppresses the changed content under the earlier settlement stamp.
- **Disposition Note**: Extend I-12 and AC5 with one end-to-end case that combines a digest-less sidecar with direct reconciliation after settlement. Keep the changed-HEAD case with a stale embedded digest as the negative control.

### D15 [SHOULD_FIX] **[RECURRING]** — A publication acknowledgment survives a change to the receipt it covers
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Storing acknowledgment only in the confirmed facts removes the older reader's ID-only acceptance. It leaves a gap between the new reader's content check and the action it authorizes. If an accepted publication is replaced with content for another HEAD after next returns close-group, the close digest is unchanged. The following next can classify the replacement as stale in the now-closed group and treat it as a receipt that is no longer open. The same gap can hide a newly arrived older-HEAD publication.
- **Rounds Seen**: 4, 5, 6
- **Pattern**: The settlement stamp distinguishes publication content by digest, while retirement carries a publication acknowledgment by receipt ID alone. A structurally valid replacement with the same ID can inherit consent for the previous publication.
- **Disposition Note**: Sections 5.1 and 5.3: the special case for closed groups is removed. A publication of a settled task is classified without HEAD and PR URL whatever the status of the group, so the close cannot hide a changed or new receipt. The next comparison halts with late_receipt, today's result for a receipt that arrives in this gap. A receipt check inside the close command was considered and not chosen: publish_pr_milestone writes under slot_lock only (communication/continuation.py:775), so such a check cannot exclude the gap.
- **Codified**: `I-7` | guard=`Take the real close-group command from next, replace an accepted publication under the same ID with another HEAD, run the command, and expect late_receipt from the following next and the receipt in a new preflight. Repeat with a new publication for an older commit.`

## Implementation checks

- [ ] D11 [SHOULD_FIX] {"entrypoint":"t3-flow.py group settle-cleanup --confirm-organized","expected":"Absent: action `settled`, the command is rejected with superseded_by_settlement, the decision is superseded and nothing is deferred. Damaged: action `settled` with the leftovers reported as deferred. Busy: nonzero exit and a byte-identical group record.","invariant":"The transition to settled closes the leftovers of a local-v2 task that has no flow record. Only a damaged record defers them, and only a busy lock fails without a write.","scenario":"Submit, claim, freeze, bind and receipt a task.settle for a local-v2 task that has no t3-flow-v1 directory, lock or record, with one held command and one open decision of that task. Repeat with a damaged record and with a held task lock."}
- [ ] D14 [SHOULD_FIX] {"entrypoint":"t3-flow.py group settle-cleanup --confirm-organized followed by t3-flow.py group reconcile --receipt-id with a valid run observation","expected":"Reconciliation returns duplicate with kind superseded_by_settlement and leaves the group, flow, and receipt files unchanged. No milestone is emitted.","invariant":"Settlement and direct reconciliation identify an unchanged publication by the same raw sidecar digest regardless of whether reconciliation synthesizes fields in memory.","scenario":"Settle a local-v2 task whose unchanged publication sidecar omits payloadDigest, then replay the queued publication wake through direct reconciliation. Also exercise settlement between the read-only and locked reconciliation checks."}
