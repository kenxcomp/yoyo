# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`
- **Effective PRD**: `6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`b21db26c5e890ab469304736e79ffdcaa9d76da041ae82269d1a78cb5efa5514`, prd=`6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`cf1d23499f261423d9aaac1d01e02311820b2913a85e25af8fd4e4e88dfec012`, prd=`6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`b67000ac9adfb6ad414d04c1216ff6a541a7a8ce706197210e9dad51797cff9a`, prd=`6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`980903f442b13080f8f998416ef7461df0b8839e2d05ae98522c1ad4c1e87774`, prd=`6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`f7faefe85d66ea4de3b3cb7eae7393419e8a68bc9b5656adc4622f754fa5f7ee`, prd=`6b926110107912686deb106999f25a1788331faad275c13752265cf699a64f16`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Answer admission lacks proof of the current invocation and a live source lead
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The receive path describes an attributed message somewhere in the owner's saved thread and source role checks against records. It does not require that the message started the currently answering run or that a fresh source thread read still shows an eligible live lead. A queued inquiry can run after its sender is archived or settled while the group record still names that sender. A historical message can also satisfy the listed attribution checks during an unrelated turn.
Section 7 Step 3 authenticates the inquiry sender solely by loading the source project's local repository and checking group records, then immediately emits fact_required (Step 5) or evaluates local resource facts (Step 6) without requiring a fresh t3_thread_read of source.leadThreadId via crossrepo.discovery.judge. Because disk records cannot show whether a lead thread is archived, settled, deleted, a subagent (relationshipToParent), or registered under a different projectId, and loading only the source repository misses excluded roles recorded in the owner's own repository, an inquiry from an inactive lead, subagent, or excluded-role thread is accepted instead of refused, violating PRD R1.2, R3.1, and AC4. Section 7 also omits an explicit self-inquiry check rejecting source.groupId == target.groupId or source.leadThreadId == target.leadThreadId.
The owner's saved thread read can hold inquiries of several earlier runs and queued later ones. The command takes no run or inquiry ID, and the design states neither how the current run is chosen nor how old the read may be. Picking the newest or first marker returns a reply for another inquiry in the current run, and the current asker then gets no valid reply.
- **Disposition Note**: As in design section 7 steps 2 and 3. The guard makes the round 1 fix testable.
- **Codified**: `I-12` | guard=`test_peer_inquiry.py: own read with an answered, a running and a queued inquiry, an old read, and an ineligible source lead`

### D2 [BLOCKER] **[RECURRING]** — A worktree match does not establish resource ownership or exclusive use
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Gate 1 promotes file location or process working directory from a discovery hint to release authority. A separately managed PID file or detached service can live in a registered task worktree, predate settlement, and pass the proposed OS checks. One port and zero established clients also fail to establish that terminating its process affects only the requested resource.
- **Disposition Note**: As in design section 8: only a registration of the exact holder proves ownership.
- **Codified**: `I-5` | guard=`test_peer_inquiry_release.py: an unregistered PID file and an unregistered listener in the task worktree are never released`

### D3 [BLOCKER] **[RECURRING]** — The release operations can touch a replacement holder
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The final observation and the action are separate operations on reusable names. The design inserts a durable journal write between them. A process can exit and its PID can be reused before SIGTERM. A replacement file can be renamed before its identity is compared, and a subsequent creator can prevent restoration. Holding a flock on the old inode does not protect the pathname.
- **Disposition Note**: As in design section 9 step 7: generation handle and identity comparison at the action.
- **Codified**: `I-6` | guard=`test_peer_inquiry_release.py: a replaced process gets no signal and a replaced file never moves`

### D4 [BLOCKER] **[RECURRING]** — The owner group lock does not fence new activity that invalidates Gate 2
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The new process probe covers visible worktree activity. It cannot see a binding written by an independent group transaction, so the window for that case starts at the first scan rather than the final probe.
- **Rounds Seen**: 1, 2, 4, 5
- **Pattern**: A shared lock on the owner's group slot blocks writes to that slot. It does not fence an independent worktree test claim or a direct host turn. A Worker or test can start using a preexisting listener after the idle snapshot, and the listener's identity and start time still match. Release can therefore proceed while the task is active.
- **Disposition Note**: The release holds repo_groups and every slot lock of the repository shared, as standing.context.active_groups_lock already does, and evaluates ownership on records read under them. A bare record in another repository or standalone flow is a named limit, because a Worker that starts there is seen by the workflow-state lock and the process check.
- **Codified**: `I-6` | guard=`test_peer_inquiry_release.py: a real worktree binding by another stream during the journal sync`

### D5 [BLOCKER] **[RECURRING]** — Gate 2 omits Worker thread post-settlement run verification and uses a single-project listing
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Round 4 changed Round 3's runCount <= ordinal comparison to runCount == ordinal, which still compares runCount against the run ordinal rather than a baseline count recorded at cleanup. A cleanup at ordinal:10 with runCount: 9 followed by one queued-and-cancelled post-cleanup message raises runCount to 10 == ordinal(10) and still passes Gate 2, while an untouched Worker with ordinal:10 and runCount: 9 is falsely declined.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Gate 2 relies on disk-only sidebar.archive.cleanup_failures(use) plus an active-threads listing and a single project listing checked only for waitingForInput and pendingBackgroundTasks. On this host, a human message wakes a settled Worker thread and runs a newer turn without updating groups/<slotKey>.json (where status remains settled and cleanupIntent.settled remains true); once that follow-up turn returns to idle, cleanup_failures is empty, active threads omits the Worker, and waitingForInput/pendingBackgroundTasks are clear, so Gate 2 falsely passes and permits releasing a lockfile or resource created during post-settlement human work. In addition, requesting a single listing of 'the project' misses Workers or recorded delegates residing in another registered T3 project of a multi-project repository and cannot observe archived threads.
- **Disposition Note**: Option (a) of the reviewer: latestRunId is the proof, the count only disqualifies, and the unstarted cancelled message is a named limit.
- **Codified**: `I-5` | guard=`test_peer_inquiry_unit.py: archived Worker with a count above, equal to and below the ordinal, also after a cancelled message`

### D6 [BLOCKER] **[RECURRING]** — Worker resume submits authSource autonomous-policy for any enabled_session, which group permit permanently rejects for non-grouped sessions
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: inquiry/commands.py reuses crossrepo.guard.enabled_session, which inspects four session scopes in order: groups/<groupId>-<refDigest8>.json plus three standalone files (sessions/<lead>.json, sessions/<groupScopeId>.json, sessions/default.json). Section 6 instructs the Main Window to submit task.resolve or task.steer with authSource='autonomous-policy' using the discovered session ID and recorded decision ID whenever an enabled session exists. However, communication/group_commands.py permit() checks exclusively autonomous_group_paths(repo, group_id, target_ref) (groups/<groupId>-<refDigest8>.json) with zero fallback to standalone or default session files. When only a standalone/default session is active, group submit accepts the command and the Dispatcher's group permit permanently rejects it with autonomous_session_missing, leaving the blocked Worker unresumed.
- **Disposition Note**: As in the authority table of design section 6.
- **Codified**: `I-15` | guard=`test_peer_inquiry.py: resume through real submit, permit and Worker prepare under a grouped, a standalone and no session`

### D7 [SHOULD_FIX] **[RECURRING]** — Gates 1 and 2 do not see unrecorded or ungrouped users of a settled worktree
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The gates check only current group tasks, their Workers, those Workers' children and recorded delegates. A settled task keeps its host worktree, and T3 or a standalone flow can open that worktree again. A new direct thread, or a standalone flow record that names the same path, is not a task of the owner's group and appears in none of the checks. The start-time rule does not help, because the reused server started before settlement.
Gate 1 passes when the resource maps to one registered non-main worktree and 'Only tasks of the owner's group name it.' However, sidebar/records.py load_repository places legacy version: 1 standalone coordinator tasks and unbound version: 2 flow records into repository.orphans (whose 'worker' field records their worktree path), outside every group's tasks and repository.uses. Checking only group tasks misses an active legacy v1 or unbound flow record that also references the worktree, risking contradictory ownership or touching a resource used by a legacy task.
- **Disposition Note**: As in design section 8, gates 1 and 2.
- **Codified**: `I-5` | guard=`test_peer_inquiry_unit.py: an active direct thread in the worktree, a standalone flow record and a second project of the repository`

### D8 [SHOULD_FIX] **[RECURRING]** — Outbound recovery can send a second inquiry for the same blocking event
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The journal stores a sendable envelope before delivery but defines no durable send-attempt transition or acknowledgment. After an accepted send whose result was lost, a later turn can obtain the same call and send it again under a different provider session. Receiver deduplication prevents a second release but still allows another peer turn. The inquiry ID also changes when the target or question changes, so an inquiry ID lookup alone cannot enforce the per-event send limit.
The rule 'No second inquiry is sent for the same event' is stated, but the only code key is inquiryId, which also digests the target and the complete resource or question. A changed target, details value or question wording for the same event yields a new ID, a new journal file and another send. In addition, a repeated ask returns the stored call unconditionally, even after the deadline or a stored terminal outcome.
- **Disposition Note**: As in design section 6, one send for each event.
- **Codified**: `I-11` | guard=`test_peer_inquiry.py: a repeated ask orders no second send after a restart, a lost result, a timeout and a changed target`

### D9 [SHOULD_FIX] **[RECURRING]** — Unspecified target-run selection in answer (--own-read) and incomplete collect contract for missing runId, send failures, and multi-page/truncated reads
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The new limits bound retries, but the revised collection contract still does not bind each input file to the requested cursor. Reaching a timestamp or the start of a run on an older page does not prove the intervening range was read.
- **Rounds Seen**: 1, 2, 3
- **Pattern**: The in-run final-reply transport leaves two run-binding contracts unspecified. First, answer reads --own-read FILE without taking --inquiry-id or --run-id and without specifying that extraction is strictly bound to thread.activeRunId; when Coordinator A has previously answered an inquiry or has a second inquiry queued behind the active turn, selecting by latest user_message can answer the wrong run and emit a mismatched reply into the active run. Second, collect assumes t3_thread_send always returns a runId that the caller passes in (which Section 15 notes is unverified), leaving no defined collect inputs or state transitions when (a) t3_thread_send fails outright (recording unreachable and autonomous audit), (b) the send reply is lost, omits runId, or is resumed later by the autonomous patrol (requiring marker-based run discovery via t3_thread_read as in communication/group_receipts.py:227-240), (c) t3_thread_wait returns a continuation next token, or (d) the target's answering run spans multiple message pages or has textTruncated=true on its assistant reply.
- **Disposition Note**: Approach simplified: page chains are gone. One newest page of 100 messages has no gap. If it does not reach its bound, the outcome is unreachable.
- **Codified**: `I-13` | guard=`test_peer_inquiry.py: marker or conflicting reply behind the newest page, and a permanently cut text`

### D10 [SHOULD_FIX] **[RECURRING]** — Reading only the last assistant message can lose a valid terminal reply
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The reply counts only as the final reply of the marked run, and the reused helper returns just the last assistant message. The plugin's own Stop hook can block the owner's end of turn after the reply was written, and the agent then writes another message. The host can also split a long text over several messages. In both cases the last message has no complete reply, so collect stores unreachable, although the owner answered and may already have released the resource.
- **Disposition Note**: As in design section 6, which reply counts.
- **Codified**: `I-13` | guard=`test_peer_inquiry.py: a reply before another message, a split reply, a repeated reply and two different replies`

### D11 [SHOULD_FIX] **[RECURRING]** — The deadline is not enforced at delivery, action, and reply acceptance
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The requester spends the budget before the first send, the receiver checks it before a potentially slow durable write, and the collector asks for a final message read after expiration without specifying the cutoff used to accept the reply. A paused caller can dispatch an expired inquiry, a slow sync can put the physical action past its deadline, and an otherwise valid late reply can appear before the final read returns.
- **Disposition Note**: As in design sections 6 and 9.
- **Codified**: `I-13` | guard=`test_peer_inquiry.py: a delay before the send, during the journal write and before the last read gives no late send, action or resume`

### D12 [SHOULD_FIX] **[RECURRING]** — The Worker route lacks a distinct, authorized continuation for contention
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The new guard blocks a literal reserved task.resolve choice. Existing Worker prepare code exposes another continuation operation and normalizes resolution text outside that guard.
- **Rounds Seen**: 1, 2, 4, 5
- **Pattern**: The design routes contention through decision.required and identifies it only in free-text summary. The current local-v2 path emits a terminal milestone for blocked and categorizes an ordinary decision.required as a product decision. The proposed continuation therefore either misses the existing blocked incident or uses the same path that the design says a peer answer must never resolve. A generic launch-card authorization also does not bind a later continuation to the original pause and its current state.
- **Disposition Note**: One classifier strips white space like prepare and covers task.resolve and task.steer in group submit, the only place where a command is frozen.
- **Codified**: `I-15` | guard=`test_peer_inquiry.py: real group submit refuses a reserved steer and a reserved choice with leading white space`

### D13 [SHOULD_FIX] — Local project selection cannot prove the specified remote and incomplete outcomes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The proposed inputs identify local projects and linked environments, but contain no mapping from a selected project ID to a linked environment. Separately, the shared project inspection distinguishes exceptions from an ordinary non-Git result. A registered project whose repository disappeared can collapse into an empty group search if that result is not handled explicitly.
Section 4's discover CLI signature accepts only --projects FILE and [--environment-links FILE], yet its outcome table promises remote_only when '--target-project' is on a linked environment (PRD R1.5). In the real codebase, t3_environment_links (--environment-links) contains only own and linked environmentId strings and carries zero project rows; crossrepo/host.py Selection requires --environment ENV and --linked-projects ENV=FILE to identify projects hosted on a linked environment. Without those options, a linked --target-project cannot be distinguished from an unregistered local project and remote_only is unreachable.
- **Disposition Note**: Section 4: --environment, --linked-projects and an unchecked result for a selected folder that is no repository.

### D14 [SHOULD_FIX] — Discovery ignores evidence that the asking group itself, or no eligible peer, holds the resource
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The caller's group is removed before local evidence is matched, and the outcome table has no result for evidence that points to the caller's own group or to a location outside every recorded task. Such positive evidence is then handled like missing evidence, and the search falls through to only_peer, many or none.
- **Disposition Note**: Section 4 steps 5-6: evidence is matched against all groups, own_group outcome, only_peer only without evidence.

### D15 [SHOULD_FIX] — A readonly fact can be answered from the wrong branch
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Discovery can select a branch, but the responder is only directed to read its own repository. The envelope and evidence give no rule for resolving the intended ref, reading its commit, and proving that the answer came from it. A coordinator whose current checkout differs from its group's target can therefore return a validly shaped answer about another branch.
- **Disposition Note**: Section 7 step 5: the fact is read at the commit of the group's target ref, which is part of the evidence.

### D16 [SHOULD_FIX] **[RECURRING]** — Session closure can permanently omit an inquiry from the Autonomous Mode audit
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Persisting identity before returning fact_required or evidence_required handles interruptions between calls. It leaves the earlier interruption between the session commit and admission commit unhandled.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The design records the autonomous decision only after the outcome and explicitly abandons retries if the session ended. If either side acted under ACTIVE=1 and the session closes before record-decision, the script rejects the append and the panel and closure report cannot see the private journal. The proposed patrol runs after this point only if its session remains active, and the design supplies no writable recovery command for the responder's pending audit.
- **Disposition Note**: The journal stores session, thread and dedupe key before record-decision. A retry finds the committed row in the live, closed or archived session record.
- **Codified**: `I-14` | guard=`test_peer_inquiry.py: stop after the real record-decision commit, then disable or replace the session and retry`

### D17 [SHOULD_FIX] **[RECURRING]** — Release Step 5 applies a 2-second limit per probe inside group_transaction, risking wait_flock 5-second timeout failures for concurrent group writers
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Moving journal writes out of the group lock fixes the original sync stall. Step 6 still calls for broader reads than an ordinary group transaction. The reused repository loader runs Git with a fixed 30-second timeout and has no deadline parameter. A slow repository scan can exhaust an unrelated group writer's five-second wait even if every explicit resource probe obeys the three-second budget.
The last disposition limits probes and journal writes and describes the rest as uninterruptible reads of small local records. It missed that those reads contain Git subprocesses, and that the session reader is documented to run before any lock. A direct implementation of step 6 with the reused functions breaks the stated guarantee and can exhaust the five-second wait of a group writer.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Section 9 Steps 4-8 hold group_transaction(..., write=False) (a shared flock on groups/<slotKey>.lock) while re-loading records, running multiple sequential OS subprocess probes (git worktree list, git ls-files, lsof, ps, ancestor ps chain), writing and fsyncing the releasing entry and directory, and performing the release action. Step 5 specifies a 2-second limit per probe rather than a cumulative hold budget. Because communication/group_store.py wait_flock defaults to a 5.0-second timeout for all group writers (group submit, claim, complete, notify, settle-cleanup), three or more probes under contention or slow lsof/git I/O can exceed 5 seconds and cause active Dispatcher or Coordinator writes to fail with 'group lock busy'.
The design promises that other writers do not fail on a busy lock, but it limits only each probe. The second check needs several process and socket probes, one more for each ancestor, and it reloads group, flow, workflow state and session. Their sum can exceed the fixed five-second wait of every group writer.
- **Disposition Note**: Git and wide scans run before the locks. Under them five known files are read and only budgeted probes start.
- **Codified**: `I-8` | guard=`test_peer_inquiry_release.py: slow git, lsof and ps after the lock with a concurrent real group writer`

### D18 [SHOULD_FIX] **[RECURRING]** — The peer's claim is the only proof that a file is a lockfile before it is deleted
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The lockfile release accepts any small, untracked, single-link file whose content is a decimal number or a JSON object with an integer pid. No rule checks that the file is a lock. That classification comes only from resource.kind in the peer's message, which I-5 forbids as gate evidence. A number in a file is not proof of a process ID, and most small numbers match no live process, so the dead-holder rule passes for ordinary data files.
- **Disposition Note**: As in design section 8: only a registered lockfile can be removed.
- **Codified**: `I-7` | guard=`test_peer_inquiry_unit.py: .nvmrc and JSON data files are never accepted as a lockfile for a release`

### D19 [BLOCKER] **[RECURRING]** — Task settlement can leave a resource intentionally retained
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The lifetime field resolves the original ambiguity at acquisition. The revision overlooks the existing completed-to-settled cleanup path when it uses the acquisition command to record a later retention decision.
- **Rounds Seen**: 4, 5
- **Pattern**: The registration records who acquired the holder. The release path then treats task settlement and the absence of retained entries in the existing workflow manifest as proof that the particular holder was abandoned. A detached preview server for manual QA can remain in the primary task worktree after cleanup without a client, an open PR, or a retained entry in that manifest.
- **Disposition Note**: Changing the lifetime to keep for the same holder and worktree preserves the recorded task, also for a completed task. It is one way and can only prevent a release.
- **Codified**: `I-5` | guard=`test_peer_inquiry.py: a completed task registers its QA listener as keep during a real settlement`

### D20 [SHOULD_FIX] — Resource ID canonicalization is undefined for owned/<digest> keys, allowing equivalent paths or ports to miss lookup and fail to replace older claims
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: Section 2 keys resource ownership records as owned/<digest of kind and id>.json with 'The newest record wins', and Section 8 relies on register replacing an older record of the same resource so that a later task or direct turn taking over the resource invalidates the prior task's claim. However, the design defines no per-kind canonicalization of resource.id across register, discover, wire.py, and answer. On macOS (where /tmp -> /private/tmp and /var -> /private/var), a task registering --kind lockfile --id ./app.lock or /tmp/wt/app.lock produces a different digest than a later registration or inquiry using /private/tmp/wt/app.lock; similarly, tcp-port ids like '3000', '03000', or '127.0.0.1:3000' hash to distinct files. As a result, a takeover registration can write a sibling file without replacing the old task's owned/ record, and valid inquiries can miss existing registrations or miscompute inquiryId.
The registration file is named by a digest of the raw kind and ID. The rules 'the newest record wins', 'replaces an older record of the same resource', 'a releasing entry with the same resource' and 'the same resource' in the pause option all depend on equality of that ID. The design never says how an ID is normalized for a kind. The repository digest is exact over bytes, so '3000', 'localhost:3000' and '127.0.0.1:3000', or '/tmp/a.lock' and '/private/tmp/a.lock', give different keys for one physical resource. The replacement fence therefore fails silently when the second registration uses another spelling.
- **Disposition Note**: One canonicalization function in wire.py for all keys and comparisons.

### D21 [BLOCKER] — The lockfile can become tracked after the pre-lock Git check
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 5
- **Pattern**: The lockfile adapter consumes an untracked result from before the journal sync. Staging that same file in the task worktree can change the Git index without changing the file contents or identity. If the Git command exits before the process probe, the final checks can pass and remove a tracked file, violating I-7 and R4.5.
- **Disposition Note**: Rename first, then check index.lock and git ls-files, then delete or link back. Git holds index.lock from before it reads the file until the index is replaced, which was checked on this host, so the rename is the fence.

## Implementation checks

- [ ] D1 [BLOCKER] {"entrypoint":"python3 -B scripts/t3-peer-inquiry.py answer --lead THREAD --group ID --projects FILE --own-read FILE","expected":"The reply carries the inquiryId of run 2, and the journal has no new entry for run 3. The old read gives evidence_required or exit 2 and no reply text","invariant":"answer handles exactly the inquiry of the owner's currently running run, from a read that is at most 60 seconds old","scenario":"The own thread read holds an answered inquiry in run 1, the running inquiry in run 2 and a queued inquiry in run 3. Repeat with a read file older than 60 seconds"}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"python3 -B scripts/t3-peer-inquiry.py answer, together with a concurrent python3 -B scripts/t3-flow.py group write command on the same group","expected":"answer returns declined for lack of time without a releasing entry or a signal, and the concurrent group command succeeds without 'group lock busy'","invariant":"The owner's release check holds the group lock for less time than the five-second wait of a group writer","scenario":"lsof and ps are replaced on PATH by versions that each take 1.9 seconds, and the listener has two ancestors"}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-peer-inquiry.py answer, together with a concurrent python3 -B plugins/t3-workflow/scripts/t3-flow.py group submit on the same group","expected":"answer releases both locks within the budget, stores aborted, sends no signal and moves no file. The concurrent group submit succeeds without 'group lock busy'","invariant":"Between taking the group lock and releasing it, every subprocess of answer is limited by the remaining part of the three-second budget, and exhaustion ends without an action","scenario":"All four gates pass in the first evaluation. A git wrapper on PATH then sleeps for six seconds on every call that starts after answer has taken the group lock"}
