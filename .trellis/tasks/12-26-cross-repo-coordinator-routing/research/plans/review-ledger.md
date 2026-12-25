# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`
- **Effective PRD**: `e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`f9b4cd2051e4372115e1318c9d7525cbf93f23f0772ca9ff074d0497085555d6`, prd=`e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`19efefb5f4170b015bd26e5d141095e3a490e836d9580691740a7659292eee0b`, prd=`e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`46c0d13fd3cea5b1abc0e9aa2fbcbc3f0556d98972c54fc16183b9548f595e23`, prd=`e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`00ffb2902ee309b964c39ee9f69fe3d40da0be5a712026962429145381f6d322`, prd=`e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`fbd0357c83c8a501d53999b463c103341ba9c964fdd6a2a95571f44ed0170c2f`, prd=`e9d103b7ee76490684d823f69ea593c2a410b0c4dd24ec8594fda2483f607bd6`

## Classes

### D1 [BLOCKER] **[RECURRING]** — New-coordinator launch reuses a payload and intake rule that need an existing binding
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The launch reuses a delivery payload that requires an existing target group ID and lead. The sole intake rule checks that identity against group board by lead. A new thread has neither binding before bootstrap, and a normal bootstrap creates the group ID locally. A named-stream title marker also does not populate the bootstrap CLI's stream argument.

The payload carries the expected target group ID, target ref, stream and lead, and a missing or empty required field is an error. Section 7.3 sends 'the handoff payload' to a thread that has no group and no lead yet. The intake rule compares the expected target with group board --lead, and section 7.1 tells the receiver to decline on a mismatch. A new thread has no board entry, so the rule either cannot be satisfied or makes the new coordinator decline. The launch also never states that the message must name the exact slot to bootstrap, so a chosen new stream survives only as a title marker. An empty stream, which is the normal default slot, also conflicts with the rule against empty fields.
- **Disposition Note**: Sections 7.1, 7.3 and 12, I-11: the payload has an `existing` and a `new` target form. The new form names only project, target ref and stream, and the receiver bootstraps that slot first.
- **Codified**: `I-11` | guard=`tests/test_cross_repo.py: the new form for the default slot and a named stream names no group or lead, and the intake rule covers all three target forms`

### D2 [BLOCKER] **[RECURRING]** — Autonomous guard reuses a session reader that cannot prove an inactive session or build a valid pending item
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The safe directory reader fixes the earlier mode problem. The released script also supports enable --coordinator default. It writes sessions/default.json with coordinatorThreadId equal to the literal default. The proposed allowlist covers an empty owner, the lead and the group scope, so it classifies this valid enabled session as belonging to another owner and can allow all three routes without a user trigger.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: Four concrete contract failures stem from delegating R6 directly to retirement.evidence.sessions and omitting pendingItem/trigger details: (1) retirement/evidence.py:404-423 checks only schemaVersion == 1 (which evaluates True for Python bool True, unlike standing/context.py:137), bool enabled, text sessionId, and string schedule.scheduledTaskId; it does not check parent directory symlink/mode safety, projectKey, groupId, targetRef, or enabled/status agreement (compare communication/group_commands.py:390-393, communication/watchdog.py:12-14, and standing/context.py:124-139), allowing mismatched or damaged session files to pass as inactive instead of failing closed per R6.3. (2) scripts/t3-autonomous-state.sh:1330 requires pendingItem.threadLink to be a non-empty string ($req_nonempty_str), exiting 2 otherwise; yet groups.bootstrap defaults leadLink to empty string (groups.py:72,158; group_cli.py:29), retirement/evidence.py:421-422 drops coordinatorLink from its returned dict, and Section 4 defines no --lead-link flag, so queue-pending fails with exit 2 whenever group.leadLink is empty. (3) retirement/evidence.py:395-402 scans three session files and can return multiple enabled sessions, but Section 9 emits only one pendingItem and singular queue-pending arguments without defining precedence or fail-closed handling. (4) Section 7.4 presents crossRepo as a closed shape containing trigger, while Section 9 states ACTIVE=0 leaves interactive flow unchanged and submit enforces Section 9; the design never states whether trigger is optional/omitted under ACTIVE=0.

The proposed guard reuses a retirement reader whose validation is sufficient to display session summaries. It can accept enabled false with status active, a mismatched group or project, or a partial session that has only a valid-looking identifier and schedule. The planner then treats that state as inactive and can emit a cross-repo call despite R6.3.

The reused function skips default.json unless its coordinatorThreadId equals the lead. An autonomous session enabled without --coordinator and without a worktree hint stores an empty coordinatorThreadId. The function reports neither a session nor an error for it, so the guard follows the unchanged interactive flow although an enabled session exists in this repository.
- **Disposition Note**: Section 9 step 4: the owner rule for default.json is deleted. An enabled default session always counts, and its queue-pending arguments use --coordinator default.
- **Codified**: `I-12` | guard=`tests/test_cross_repo.py: sessions enabled by the real script with no coordinator and with --coordinator default`

### D3 [SHOULD_FIX] **[RECURRING]** — A bound cross-repo task can return to queued, be rejected and be relaunched without settlement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The revised guard correctly refuses updates after settlement. A linked Worker can legitimately have awaitingRemoteRecheck set, then successfully finish explicit cleanup. settle_cleanup leaves that flag behind, so archive and retirement still report unfinished work and the Dispatcher can no longer clear it through either runtime alias.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: To enforce I-6 (a bound cross-repo Worker is never replaced and closes only through task.settle), Section 8 blocklists only {settled, completed, closed, rejected} in set_remote_task_state and turns a missing status on a queued task into running. However, communication/group_receipts.py:402 stores any explicitly supplied status verbatim, so passing --status queued keeps a bound task in status queued. Then communication/group_commands.py:46-50 (_mark_rejected_launch_task) marks that bound task rejected when its launch command is rejected, and communication/group_commands.py:205-208 allows a new task.launch to overwrite launchCommandId with a different crossRepo target while the old Worker binding remains on the task entry. In addition, group_cli.py:175 makes --worktree optional and group_receipts.py:404-405 omits writing worktreePath when absent, yet Section 8 does not explicitly require --worktree (and non-empty thread.worktreePath) on first binding; nor does submit reject a second distinct task.launch commandId for a non-rejected declared task even though worker-launch refuses any commandId != task.launchCommandId.

The proposed terminal-status blacklist still allows an explicit queued status. After binding, either runtime alias can write queued, and group complete can then mark the launch task rejected. The task is considered closed without a cleanup receipt. Relaunch of that rejected task transfers command ownership while the baseline retains the old runtime fields.

The hook refuses settled, completed, closed and rejected, and turns a missing status on a queued task into running. It does not refuse an explicit --status queued. The status stays queued beside a bound Worker, and rejecting the launch command then marks the task rejected, which counts as closed. A denylist of terminal words does not protect the settled rule that a bound Worker's task closes only through task.settle.
- **Disposition Note**: Section 8, settle_cleanup row and I-6: the settling transaction of a declared task also clears awaitingRemoteRecheck. Late runtime updates stay refused.
- **Codified**: `I-6` | guard=`tests/test_cross_repo_groups.py: settlement from awaiting_remote_recheck, then archive and retirement checks`

### D4 [SHOULD_FIX] **[RECURRING]** — Discovery accepts records and thread reads without the fields that decide eligibility
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 6 step 6 validates only matching threadId and boolean settled/archived on a saved t3_thread_read, then step 7 passes the read to sidebar.placement.is_subagent and accepts a host 'thread_not_found' answer as deleted. In plugins/t3-workflow/sidebar/placement.py:41-42, is_subagent(row) uses direct dict indexing (row['relationshipToParent'] not in (None, '', 'fork')), assuming sidebar.observations.parse_row already populated the key and validated its type as None or str. Passing a raw t3_thread_read that omits relationshipToParent raises KeyError, while a malformed non-string value (e.g. int or dict) silently evaluates True and hides a corrupt read as an excluded subagent instead of failing closed per AC4. Section 6 also omits validating thread.projectId (present in tests/fixtures/sidebar-host.json:16) against Repo B's registered projects/group.project and does not specify the exact host deleted sentinel shape used in retirement/evidence.py:124 (_tag == 'OrchestratorMcpFailure' and code == 'thread_not_found').

The design treats missing group status as an error and requires complete lead evidence, but the reused group reader defaults absent status to active. The planned host check requires the thread ID and liveness flags without requiring the registered project and relationship fields that establish eligibility. As written, a record with deleted status or a partial lead read can be accepted or silently dropped instead of refusing routing.
- **Disposition Note**: Section 6, I-2: explicit group status and full type checks of the thread read, including relationshipToParent and projectId, before any classification. Deleted has one exact shape. Environment links are validated in section 5.
- **Codified**: `I-2` | guard=`tests/test_cross_repo.py: missing group status, malformed relationshipToParent, foreign project and malformed environment links never give none, one or many`

### D5 [SHOULD_FIX] **[RECURRING]** — One registered project with a missing or broken folder aborts Repo B resolution
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 5 step 3 matches user input by exact project ID, real workspace path, or the same Git common directory via sidebar.records.common_directory. In plugins/t3-workflow/sidebar/records.py:226-235, common_directory(cwd) invokes subprocess.run(['git', 'rev-parse', '--git-common-dir'], cwd=cwd) and raises FileNotFoundError if cwd does not exist on disk, or ValueError('git rev-parse failed') if cwd is a broken linked worktree whose parent repository was deleted (stderr says 'not a git repository: <path>', which does not contain 'not a git repository (or any'). When a user supplies a linked worktree path for Repo B (so exact workspaceRoot does not match) and t3_project_list contains any unrelated stale or deleted project folder, probing common_directory across all active projects aborts resolve with Exit 2 instead of resolving healthy Repo B.

Matching by Git common directory calls sidebar.records.common_directory for registered projects. That function returns None only for a folder outside Git. It raises for a folder that no longer exists and for a linked worktree whose repository is gone. The design defines no outcome for a registered project whose folder cannot be inspected. Under the general error rule, one unrelated stale project then blocks every route. Skipping it silently would be wrong too when it is the project the user named.
- **Disposition Note**: Section 5: only the requested project must be readable. Other broken folders are listed as unchecked.
- **Codified**: `I-2` | guard=`tests/test_cross_repo.py: a broken unrelated project is only listed under unchecked, the same defect in the requested project is an error`

### D6 [BLOCKER] **[RECURRING]** — launch lacks host-read evidence and a confirmed takeover flag for inactive-lead occupied slots
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 7.3 states that launch re-reads Repo B's groups and branches on whether an active disk group has a live lead (slot_occupied), an inactive lead (slot_occupied marked inactive, after which the user confirms a takeover and the launch message instructs bootstrap --takeover), or a live lead on another slot (other_active, bypassed via --despite-active). However, launch defines neither --read THREAD=FILE inputs nor an evidence_required outcome, even though disk records alone cannot distinguish a live lead from a settled, archived, or deleted lead. Furthermore, once the user confirms taking over an inactive-lead slot (the common zero-live-coordinator Option (a) case when Repo B still has a stale active group on the default branch), Section 7.3 defines no explicit flag (such as --takeover-inactive) to emit the t3_thread_launch hostCall instead of returning slot_occupied again.
- **Disposition Note**: Section 7.3: resolved by removal. launch decides from records alone, always refuses an occupied slot and never takes over, so it needs no lead evidence and no takeover flag.
- **Codified**: `I-11` | guard=`tests/test_cross_repo.py: an occupied slot with a live and with an inactive lead gives slot_occupied without a call and without a takeover hint`

### D7 [SHOULD_FIX] — Local environment alias normalization breaks raw string checks in freeze_cleanup_intent and leaves worker-launch environmentId unspecified
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 7.4 sets crossRepo.environmentId to local for local Repo B dispatch, while skills/t3-branch-coordinator/SKILL.md:51 and prd.md:50 allow Repo A's group.environment to be this machine's real environment ID (for example env-mac-1). Section 8 says guard uses environment_of to treat local and group.environment as equal, so set_remote_task_state can accept and store env-mac-1 (or local). However, communication/group_receipts.py:179 (require(environment_id == auth_env, ...)) and :194 (intent['environmentId'] == resolved_env) in freeze_cleanup_intent use raw string equality without environment_of, causing cleanup freeze or idempotent replay to fail with 'cleanup environmentId conflicts with bound task environmentId' whenever one call passes local and another passes group.environment. Furthermore, Section 7.4 (worker-launch) does not state whether t3_thread_launch omits environmentId for local targets and includes environmentId only for linked remote targets (the host convention enforced in sidebar/layout.py:13-16 and retirement/evidence.py:55).
- **Disposition Note**: Section 8 row Environment: both local names become `local` in remote-state and freeze-cleanup. Section 7.4 step 2: environmentId is passed only for a linked target.

### D8 [BLOCKER] **[RECURRING]** — The frozen Worker payload has competing sources for its destination
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The payload freezes the approved base in crossRepo.baseRef and independently supplies launch.workspaceStrategy. The admission hook validates the declared target but leaves equality and precedence between those fields unspecified. Freezing and checking the envelope digest preserves any disagreement. A Worker can receive its execution card and start on an unapproved base before remote-state runs.
- **Disposition Note**: Section 7.4, I-5: launch is a closed shape with title and message only. worker-launch derives every destination field from crossRepo, and targetBranch is the only branch field.
- **Codified**: `I-5` | guard=`tests/test_cross_repo_groups.py: a launch object with project, environment or workspace fields is refused, and the host call takes its destination only from crossRepo`

### D9 [BLOCKER] **[RECURRING]** — First binding can claim an unrelated Worker in the correct repository
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `new_evidence` — The rule itself is right and settled. The disposition assumed that the stored text begins with the sent text, and the test plan uses only fixtures. No repository fixture shows the text of an agent-sent message.
- **Rounds Seen**: 1, 4
- **Pattern**: A thread read can prove that a supplied thread owns a particular worktree in Repo B. It cannot by itself prove that the thread was created for this task's frozen launch request. Two legitimate Workers in the same project and environment can each satisfy every proposed first-binding check. Once the wrong binding is recorded, explicit cleanup trusts it.
- **Disposition Note**: implement.md check before the binding hook: capture the message shape of an agent launch from the host and add it to the fixtures of tests/test_cross_repo_groups.py, together with the attributed and quoted-marker cases.

### D10 [SHOULD_FIX] — Linked worktree identity is resolved against Repo A's filesystem
- **Status**: `disposed` | **Disposition**: `rejected`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design promises linked dispatch without interpreting Repo B's paths locally, but retains a shared path normalizer that follows local symlinks. Distinct linked paths can collapse to the same Repo A path. A local symlink change can also invalidate matching evidence from the linked host during cleanup.
- **Disposition Note**: Rejected as a defect of this design. normalize_worktree_path (communication/group_store.py:387-393) already serves every remote-legacy task at group_receipts.py:149-194, 282-296 and 355. Cleanup and settlement also require the same bound workerThreadId and environmentId (group_receipts.py:165-181, 278-287, 346-356), so two aliased paths cannot select another Worker, and a changed local link only refuses. The new part, first binding of a linked target, now compares the unchanged path texts (section 8).

### D11 [SHOULD_FIX] **[RECURRING]** — An active coordinator in an unrelated slot can strand an authorized zero-match launch
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Discovery can legitimately return zero for a branch or stream filter while reporting an already-known coordinator elsewhere. After the user chooses creation, launch returns other_active for that unrelated coordinator and accepts an override only from the multiple-match question, which this user never received. The requested default slot can be vacant and still have no permitted launch path.
- **Disposition Note**: Section 7.3: launch takes the IDs shown to the user. Shown groups on other slots do not block. Only a new unshown group returns groups_changed.
- **Codified**: `I-1` | guard=`tests/test_cross_repo.py: a shown group on another slot does not block a launch, a new unshown group gives groups_changed without a call`

### D12 [SHOULD_FIX] **[RECURRING]** — Replanning a lost coordinator launch reply can change the call or hide its result
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The recovery table equates repeating planning with retrying the original host operation. A successful launch can already have bootstrapped, so the second planner invocation sees an occupied slot. If bootstrap has not happened, model preferences can still change while the request ID remains the same. Neither case guarantees the original call or returns the link of the already-created thread.
- **Disposition Note**: Sections 4 and 11, I-13: the prepared call is saved and retried unchanged. The preparing command is never repeated for a retry. A lost file is recovered by the handoffId in the first message.
- **Codified**: `I-13` | guard=`tests/test_cross_repo.py: a saved launch call stays valid after bootstrap and after a changed HANDOFF role`

### D13 [SHOULD_FIX] **[RECURRING]** — The legacy decision route ends at Repo A's Main Window
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The revision prevents late decision creation and deduplicates recovered reports. It leaves previously queued question deliveries eligible after the corresponding decision becomes superseded.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The design defines an inbound legacy report and a Repo A notification. It does not define how a user decision returns to the bound Worker or how updates reach the replacement Dispatcher after rotation. Following the existing grouped decision instructions takes task.resolve or plan.approve into the local flow path, which this Worker deliberately does not have.
- **Disposition Note**: Section 8, settle_cleanup row: the settling transaction also supersedes the pending notification.deliver items of the decisions that it supersedes. The notification records stay for replay.
- **Codified**: `I-14` | guard=`tests/test_cross_repo_groups.py: notify without acknowledgement, settlement, then pending-deliveries has no call for the question`

### D14 [SHOULD_FIX] **[RECURRING]** — Autonomous cross-repo launch is still admitted through the other unvalidated transport modes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design refuses every autonomous remote-legacy launch because an undeclared payload cannot be recognized as cross-repo. The same is true of local-direct-legacy and non-shared-legacy: submit validates the payload only for local-v2. An autonomous-policy command with one of those modes and a free-form payload that names Repo B is admitted and frozen. The declared-target check does not run because nothing is declared.
- **Disposition Note**: Sections 8 and 9, I-8: autonomous task.launch is refused in every mode except local-v2.
- **Codified**: `I-8` | guard=`tests/test_cross_repo_groups.py: autonomous and standing task.launch are refused in every transport mode except local-v2, and an identical replay still returns`

### D15 [SHOULD_FIX] **[RECURRING]** — The frozen direct-dispatch card needs values that exist only when the Dispatcher launches
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Round 4 reverted D15's Round 2 disposition (injecting the report address inside worker-launch) and introduced a separate worker-send --report-address message without defining a lifecycle/cleanup gate, a verified send mode, linked environmentId propagation on worker-send, or how a linked remote Worker can route reports back to Repo A's local Dispatcher.
- **Rounds Seen**: 1, 4
- **Pattern**: dispatch freezes launch.message as a Section B1 card at submission, and worker-launch builds the call only from the frozen payload. The B1 card has to contain the HOST batch model configuration and the thread to report to. The Dispatcher resolves the HOST batch only after it claims the command, and the active Dispatcher can be unbound at submission or replaced before launch. The design adds the HOST selection to the launch arguments but does not say what the card contains for either value. The Worker therefore gets an unfilled or stale card, or reports to a retired Dispatcher.
- **Disposition Note**: The separate report-address message is deleted instead of fenced. The Worker reports in its final reply, as the existing remote-legacy mode already requires, and the Dispatcher pulls through notifyOnCompletion, t3_thread_wait or awaiting_remote_recheck. No address can be stale, unordered, late or unroutable. worker-send passes environmentId for a linked target only.
- **Codified**: `I-13` | guard=`tests/test_cross_repo_groups.py: identical worker-launch output for one envelope, no address or placeholder in the message, environmentId only for a linked Worker`

### D16 [OPTIONAL] **[RECURRING]** — The envelope check needs an explicit scope to keep I-9 true for undeclared tasks
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: frozen_target raises on an unreadable or changed envelope, while I-9 promises that an undeclared task behaves exactly as today. remote-state and freeze-cleanup do not read the launch envelope today. An undeclared remote-legacy task whose envelope is damaged would therefore start to fail, because the code cannot tell whether it was declared. freeze_cleanup_intent and pr.merge also serve local-v2 tasks and tasks without a launchCommandId.
- **Disposition Note**: Section 8 and I-9: frozen_target reads nothing for other tasks, and the damaged-envelope exception is stated.

### D17 [OPTIONAL] **[RECURRING]** — The stream marker in the launch title does not have the effect that justified it
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The marker was added so that the existing handoff matcher does not route a pending named-stream window as the default slot. That matcher drops every unbound thread whose ID starts with mcp:launch: before it reads any title, and a coordinator launched with t3_thread_launch has such an ID. The marker therefore changes no routing for this route.
- **Disposition Note**: Section 7.3: plain title without a routing claim, and the visibility limit is documented.

### D18 [BLOCKER] **[RECURRING]** — A Worker search miss can authorize rejection while the launch is still in flight
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The disposition protects sendIntentAt from resultRef updates. After recording intent and issuing the host call, an authorized Dispatcher can still run the default group complete before remote-state. Rotation then hides the completed command from claim, and authorize_command cannot recover it. Conversely, a crash after binding leaves an open launch for which worker-launch refuses to produce another call. The recovery table defines neither this bound branch nor the launch completion condition.
- **Rounds Seen**: 2, 3, 4
- **Pattern**: The recovery table treats zero visible marker matches as proof that no Worker was created. If T3 accepted the launch but has not exposed its first message, the replacement Dispatcher can reject the command while the original Worker is still starting. A subsequent launch receives a different command ID, marker and request ID, leaving the original Worker unmanaged. The lost-file branch also regenerates the original request using potentially changed Dispatcher and model arguments.
- **Disposition Note**: I-15, I-16 and sections 7.4, 8, 11. Only the thread that recorded the intent gets the call again. Another Dispatcher searches for the marker and otherwise sets reconcile_required. Completion needs the recorded binding, a bound open launch finishes without a call, and rejection after the intent needs host_refused for the first and only call or the user's confirmation. Live deduplication is D23.
- **Codified**: `I-15` | guard=`tests/test_cross_repo_groups.py: no call for a second Dispatcher, crash between binding and completion, failed retry after an unclear first call`

### D19 [SHOULD_FIX] **[RECURRING]** — Completing a declared command is allowed without its send intent or Worker binding
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The completion hook now asks for evidence, but the selected predicate does not establish the effect required by I-16. The design explicitly treats immediate run assignment as sufficient and supplies no recovery outcome for an assigned run that never executes.
- **Rounds Seen**: 4, 5
- **Pattern**: The hooks guard dispatched and rejected but leave completed unrestricted, and completed is the default of group complete. A Dispatcher that omits --status or completes too early makes the command terminal while its effect is missing. The new rules then close every normal way back.
- **Disposition Note**: I-16 and section 8: proof is exactly one non-null run with the marker whose status is completed. Queued and running keep the command open. Failed, cancelled and interrupted allow rejection with run_ended, which leaves the decision open.
- **Codified**: `I-16` | guard=`tests/test_cross_repo_groups.py: complete and freeze-cleanup with a marked message without a run and with a queued, running, cancelled, failed and completed run`

### D20 [SHOULD_FIX] — The manually named destination has no handoff path
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: The coordinator offers a manually named destination when Repo B's records are inaccessible, but both handoff target forms depend on a local group check or a new bootstrap.
- **Disposition Note**: Section 7.1: a third target form, named, for a thread that the user names after remote_only or not_registered. It checks host identity and liveness, opens no Repo B path and applies the session rule. The receiver checks its own authority.

### D21 [SHOULD_FIX] **[RECURRING]** — Saved handoff retries can bypass the target recheck
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Preparing again with fresh evidence blocks a retry against the old group. After rediscovery, the same thread can lead a newly bootstrapped group. Reusing the source request ID and thread ID then gives the changed target block the old delivery identity.
- **Rounds Seen**: 4, 5
- **Pattern**: The same saved call is used for replay and implicitly treated as proof that the recipient remains eligible. Exact request bytes preserve idempotency, while eligibility can expire independently.
- **Disposition Note**: Section 7.1: both IDs are digests of source group, request ID and the complete target block. target_changed returns the original handoffId for the search.
- **Codified**: `I-13` | guard=`tests/test_cross_repo.py: close and bootstrap again under the same lead gives a distinct identity, and an unchanged route gives the same call`

### D22 [SHOULD_FIX] **[RECURRING]** — A selectable coordinator can have an empty link
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The revision handles an empty link but does not establish that a nonempty record link belongs to the selected lead. It also checks for a link before excluding settled, archived, or subagent reads, although those leads require no selectable link.
- **Rounds Seen**: 4, 5
- **Pattern**: The candidate schema permits an empty display destination even though coordinator selection and handoff confirmation require a clickable thread link.
- **Disposition Note**: Section 6 step 8: eligibility comes first, then the link. leadLink counts only when it contains the lead's thread ID.
- **Codified**: `I-4` | guard=`tests/test_cross_repo.py: takeover that kept the old leadLink, and a settled lead without a link beside a healthy candidate`

### D23 [BLOCKER] — The test plan does not prove host deduplication after acceptance
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 4
- **Pattern**: The proposed fixture tests can prove identical arguments and local state transitions. They cannot prove how the supported host handles an already accepted request whose reply was lost.
- **Disposition Note**: Use an implementation release check for I-13 and I-15 that records host-observed thread and message identities before and after retry. Fixture tests continue to cover the local state machine.

### D24 [SHOULD_FIX] — Repo B Stop Hook fail-open behavior on Repo A's HMAC cleanup header lacks a planned executable test in Section 13
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 4
- **Pattern**: freeze_cleanup_intent emits dispatchRenderVersion: 2 authorizedMessage prefixed with Repo A's HMAC header [t3-bind:cleanup:<groupA>:<taskA>:<cmdA>:<hmac>] (communication/group_receipts.py:186-190). Static inspection of policy/stop_guard.py:159-169 and 444-500 shows verify_bind_claim returns None and handle_stop fails open when evaluated in Repo B, even if Repo B has its own active Project Group. Section 10 and Section 14 step 6 explicitly state this must be verified before release, but neither existing tests/test_stop_guard.py nor Section 13 includes an executable test case exercising handle_prompt_bind and handle_stop in Repo B with Repo A's cleanup authorizedMessage.
- **Disposition Note**: Add the cross-repo Stop Hook check to AC9/Section 13 verification and implement.md so it runs in the regular unittest suite.

## Implementation checks

- [ ] D23 [BLOCKER] {"entrypoint":"Invoke the saved hostCall from t3-cross-repo.py handoff, launch, worker-launch and worker-send through the supported t3_thread_send or t3_thread_launch interface.","expected":"Host evidence shows one launched thread or one queued message per logical request. Where a result is inconclusive, the workflow keeps the original operation open and issues no replacement ID.","invariant":"I-13 and I-15 require an exact retry of an accepted operation to preserve one logical host effect.","scenario":"Accept the first call, withhold its reply from the calling workflow, then retry with the identical arguments and clientRequestId. Rotate the Dispatcher before retrying Worker operations and include a linked destination for those operations."}
- [ ] D24 [SHOULD_FIX] {"entrypoint":"python3 -m unittest plugins/t3-workflow/tests/test_cross_repo_groups.py (invoking communication.group_receipts.freeze_cleanup_intent on Repo A and policy.stop_guard.handle_prompt_bind + handle_stop on Repo B)","expected":"Both handle_prompt_bind and handle_stop return {} (allow stop with no decision='block'/'continue'), and Repo B's hook-state directory contains no session binding file for that sessionId.","invariant":"I-7 and Section 10: Repo A's dispatchRenderVersion 2 cleanup bind header sent to a Repo B Worker must never block Repo B's Stop Hook or write hook session state into Repo B.","scenario":"Freeze cleanupIntent in Repo A for a bound local cross-repo task to obtain authorizedMessage carrying [t3-bind:cleanup:<groupA>:...], then feed that prompt and a stop payload into handle_prompt_bind and handle_stop for a Repo B worktree whose Repo B has its own active Project Group."}
- [ ] D3 [SHOULD_FIX] {"entrypoint":"t3-flow.py group remote-state and group task-state, followed by t3-flow.py group complete --status rejected","expected":"The binding with --status queued is refused. With an allowed status, rejecting the command leaves the task open, and group close without --force is refused until task.settle finishes.","invariant":"I-6: a bound cross-repo Worker's task closes only through task.settle and the remote cleanup settlement.","scenario":"Submit and claim a declared remote-legacy launch, bind its Worker with valid read evidence and --status queued, then reject the launch command."}
- [ ] D9 [BLOCKER] {"entrypoint":"t3-flow.py group remote-state --worker-read with a saved t3_thread_read of a Worker that the Dispatcher launched through t3_thread_launch","expected":"The real read and the attributed fixture bind. The quoted marker and the later message are refused. The saved pages pass retirement.messages.parse with whole=true and contain the thread, project and worktree fields that the binding check needs.","invariant":"A Worker that was launched from the frozen call of a command can be bound, and a thread without the exact marker of that command cannot (I-5).","scenario":"Launch a disposable Worker from an agent thread with the marker as the first line of the message. Save its message pages and pass them to remote-state. Repeat with a fixture whose stored text has a host attribution line before the marker, and with one where the marker appears only inside a sentence or in a later message."}
