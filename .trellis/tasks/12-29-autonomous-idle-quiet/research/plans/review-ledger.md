# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Effective PRD**: `374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Dirty Since Step-Back**: `2` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`9f0803f9973adfdd6919bb707f64a46698e20cf809ba06451db68bba5c39f3c9`, prd=`374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`13e87a431944927dbdf56eeef610de67e9487ed61f47c6973fc3d32e9fac8004`, prd=`374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`bdb53ef9f48c43d198b95e0d2f9df67cdde5899ccd4db439fa45052facef12b9`, prd=`374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`38dc5413389aa3d2ebb05878a2bb0eb85f83f577904d0cea171dc6a86ad9d2a0`, prd=`374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`3dc7a244708d2670087361e8734a70c4f6bf07e8a09f0c9aab6aa583c582e757`, prd=`374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`
- **Round 6** (`incremental` / `incremental`): verdict=`dirty`, design=`373ec795770b2c98a610920f49c2dc6fe7fda1cf9c0096a9409111e370f0b1ef`, prd=`374fa4e84a2c07d079520e9a3421ecfbc7e53e0b79477934fb88becd2f81311a`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Settlement of an interrupted pause depends on undefined host evidence, so debt may never clear and the feature may ship inert
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: [slot3] The state machine clears an outstanding disable only on an acknowledged result or on 'host evidence that the dispatch can no longer apply'. The design never says what that evidence is. The documented host contract offers only an update by ID, a listing and a delete, with no operation status or compare-and-set. The locked synthesis itself marks this capability UNVERIFIED (B12). If calibration finds no such evidence, the design defers further pauses for that binding and keeps pause issuance out of the shipped prompt. No decided design then delivers the PRD goal.

[slot1] The design introduces a separate patrol-dispatch CLI step between prepare/hint and schedule_task (on both pause and idempotent resume), requires patrol-dispatch to record the caller's executing thread and run identity, and requires unspecified 'host evidence that the dispatch can no longer apply' to retire a lost pause response while deferring further pause/create actions if the host cannot disambiguate the outcome. Splitting patrol-dispatch from patrol-check adds an extra lock cycle, schema phase, and agent round-trip without closing the race window between CLI return and schedule_task execution—contrary to the repository's existing single-step hostCall pattern in group_outbox.py and wip/delivery.py. Moreover, T3 agents do not receive their active runId in environment variables (and workers are forbidden from self-reporting runId), while the live schedule_task and list_scheduled_tasks MCP schemas expose no mutation fence token or in-flight update query. Leaving the lost-response settlement contract undefined means a single interrupted pause call leaves un-clearable resume debt and permanently disables future pauses for that session (violating R-7 and AC-5).
- **Disposition Note**: Settlement now needs no host evidence beyond the documented tools. Only the lead pauses, through one synchronous call, and any later lead command settles it from the schedule's reported enablement (Host facts, I-3, patrol-confirm). Deferral of pauses and the shipping gate are deleted. The calibration was run: paused schedules are listed, a late update of a deleted ID answers task_not_found.
- **Codified**: `I-3` | guard=`A lost or late answer never settles an operation: only a schedule state that the fake host reports for it changes the session (AC-4, AC-5)`

### D2 [BLOCKER] **[RECURRING]** — The separate dispatch phase adds a step without a guarantee and creates a lost wake-up when it is skipped
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The adopted change fixes delivery before the disable lands. The new failure is in notification replay after delivery. A same-ID replay returns only a still-pending outbox entry. After acknowledgement, it returns no wake. A replay after Dispatcher rotation can also conflict because the notification requires the new epoch while the stored payload carries the old one.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: [slot3] patrol-dispatch is only a local record written before the host call. An agent can still stop between that record and the call, so prepared and dispatched are equally uncertain. The design nevertheless treats 'prepared, not dispatched' as proof that no disable was sent and lets an admission supersede the pause. The answers already contain the exact host call, so an agent can execute it without running patrol-dispatch.

[slot1] design.md:49 leaves the Prepare lock-release protocol conditional ('If the group lock is released before the session write, retain the session lock across that write and have post-commit hooks acquire the session lock before deciding whether an intent exists'). Acquiring autonomous_session in post-commit hooks via group_store.file_lock(write=False) raises FileNotFoundError when the sibling .lock file is absent (such as absent sessions or legacy/fixture JSON files without a .lock), whereas file_lock(write=True) creates directories and .lock files on absent/disabled/standalone paths (violating AC-7 and AC-8) and unnecessarily serializes every active-session group submit on autonomous_session.lock. Holding both autonomous_session (rank 1, LOCK_EX) and group (rank 3, LOCK_EX) across the atomic os.replace of the session file is already legal under LOCK_RANKS and eliminates the entire window against group and grouped t3-flow.py writers.
- **Disposition Note**: Same root as D14 on the lead side. Delivery is not completion: the operation stays until the host reported the schedule enabled, and each later Dispatcher turn that sees work can send one more message. The lead repeats a failed host call once and then ends the turn.
- **Codified**: `I-2` | guard=`Real Worker result and Dispatcher entrypoints: the message is acknowledged, the lead stops before the enable call, a second work event brings the lead back and the schedule is restored; a settled operation without work sends nothing (AC-4, AC-5)`

### D3 [BLOCKER] **[RECURRING]** — Unbounded historical PR discovery (state=all across all historical threads, full-repo pull_request_list, and re-reading merged PRs) deadlocks on deleted/offline threads and defeats context hygiene
- **Status**: `optional` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Reopened**: `new_evidence` — The D3 disposition removed repeated reads for pull requests of the group's own repository. The exemption for another repository names a command that can never exist for a declared cross-repo task.
- **Rounds Seen**: 1, 4
- **Pattern**: [slot1] The design requires listing all PR states across every thread in group ownership history (current lead, Dispatcher, all task and cleanup threads, remote workers, previous leads, retired Dispatchers), paginating complete repository pull_request_list pages for branch discovery, reading published_pr_url from CR state, and calling pull_request_read for every distinct discovered or mandatory PR even when already proven merged by a completed pr.merge command—while treating any unqueryable subject as permanently unknown under a 5-minute freshness cap. Because group records retain all historical threads forever, deleted threads return thread_not_found, remote worker environments may be offline, settled task worktrees holding crState are legitimately deleted, pull_request_list has no branch filter so state=all paginates every historical PR in the repository, and GitHub merged PRs cannot reopen, this causes permanent pause deadlocks on mature groups, exceeds the 5-minute freshness window, and floods the Coordinator Main Window with O(tasks + repo_PRs) tool calls—contradicting the PRD's core context-hygiene goal.

[slot3] The check rereads every thread the group ever owned and every PR it ever published, including PRs already proven merged, within one five-minute window. Any subject that the host cannot read makes the dimension unknown. The cost rises with each finished task, while the subjects most likely to be unreadable are those of finished tasks. A failed check costs far more context than today's empty patrol and repeats every hour, which defeats the goal.
- **Disposition Note**: The complete open list of the repository is the authority. Closed and merged pull requests need no read. Thread reads are limited to the lead, the active Dispatcher, unsettled tasks and tasks without a branch or URL. thread_not_found is final (I-6).

### D4 [BLOCKER] **[RECURRING]** — Off-path pre-cleanup fencing and in-flight replacement schedule cleanup have no CLI protocol and contradict t3-autonomous-state.sh and retirement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The new former-lead wait only runs when boundThreadId differs from the current lead. Bootstrap permits the same thread to regain ownership without waiting and without changing the session binding. Start with A bound, take over to B, let B delete A's schedule and obtain a rebind instruction, then hold B before creation. Take over back to A. The stored binding still names A, so A can rebind or disable without waiting for B. If B creates a schedule and loses the answer, its refused bind and caller cleanup cannot remove it.
- **Rounds Seen**: 1, 3, 4, 5
- **Pattern**: [slot1] The design requires the disable path to fence new patrol and repair dispatches before schedule deletion and to reconcile any in-flight replacement creation before reporting successful cleanup, yet defines no pre-cleanup fencing command or persisted fence field. In the codebase, t3-autonomous-state.sh disable runs strictly after host deletion, fails closed if schedule.scheduledTaskId is non-empty without --schedule-cleanup-status, and silently defaults cleanupStatus to 'none' when scheduledTaskId is empty—ignoring any in-flight repair in patrolOperation. Likewise, coordinator retirement reads only schedule.scheduledTaskId and executes delete_scheduled_task followed directly by disable, so a repair-in-progress session can disable with cleanupStatus=none while leaving a replacement schedule orphaned, and nothing fences concurrent patrol/repair writes during cleanup.

[slot2] The off procedure fences patrol and repair before deletion, but retirement builds its own deletion and disable steps. The proposed retirement change only covers hidden paused schedules. An in-flight replacement can be created after retirement inventories schedules. Retirement can then disable the session using a receipt for the old ID, or use a later binding with a deletion receipt that never covered that binding. A lost create reply leaves no caller to run the proposed late cleanup.

[slot3] The design requires patrol operations to be fenced before the schedule is deleted, but names no command, field, phase or crash recovery for that fence. The existing order is delete on the host, then one disable call that needs the cleanup result. The design also sends every empty binding to repair, although an empty binding is the normal state between enable and bind-schedule and already has an owner.
- **Disposition Note**: schedule.boundThreadId is replaced by schedule.transfers, the length of the append-only previousLeads at the last verified ownership. A takeover is unfinished while the list is longer, so a return to a former window is a new takeover and waits for the other window. The rebind operation carries the same number.
- **Codified**: `I-5` | guard=`Real bootstrap A to B to A with B held before its creation and a lost answer: A waits before rebind and before cleanup, then exactly one schedule exists in the window of A, or zero after disable (AC-6, AC-8)`

### D5 [BLOCKER] **[RECURRING]** — Initial schedule creation and empty-binding repair have separate owners
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: An empty binding is normal between grouped enable and its first bind. The design uses that same state as a reason to create a repair schedule with a separate request identity while retaining the normal creation path. If the original create is in flight or its result was lost, an exact-ID absence check cannot identify it because there is no bound ID. A losing bind can leave an enabled hourly schedule with no owning session record.
- **Disposition Note**: Enable and rebind share one lookup by bound thread and session ID in the title, before any creation. An empty binding goes to the enable step. Rebind needs a bound ID that is proven absent.
- **Codified**: `I-3` | guard=`An enable that stops after the creation, or loses its answer, adopts its first schedule at the next check and leaves exactly one (AC-5)`

### D6 [BLOCKER] **[RECURRING]** — An outstanding resume can undo a later confirmed pause
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design tracks unresolved disable calls across resume, but specifies a single-dispatch rule only for pause. Two callers can receive the same repeatable resume hint. One enable can complete, work can finish, and the next patrol can confirm a pause while the second enable is still outstanding. If that enable lands later, the schedule runs while the session reports idle_paused. Rejecting the stale confirmation cannot undo the host mutation.
- **Disposition Note**: Settled with a smaller mechanism than symmetric dispatch tracking. A stale confirmation names an old operation ID and is refused, so state cannot be marked active wrongly. A late enable only starts one patrol, which finds the schedule enabled and pauses again. No work is lost (Interruptions, AC-4).
- **Codified**: `I-3` | guard=`A late enable after a newer pause ends in one patrol and one new pause, and an answer to an old operation writes nothing (AC-4)`

### D7 [BLOCKER] **[RECURRING]** — Takeover can resume a patrol in the former Coordinator window
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Round 3 added settle to bootstrap (including reentered) and ordered ownership before work in patrol-check, but left takeover recovery exclusively dependent on re-running group bootstrap because neither patrolOperation nor schedule.boundThreadId records ownership mismatch on disk.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: A takeover changes the live lead while preserving the group and Autonomous session identity. Its old schedule can still exist and be bound to the previous lead. The exact-ID enable operation preserves that binding, while repair is reserved for absence. Treating takeover as another resume producer therefore either restarts injections in the former window or leaves the new lead with no executable recovery.
- **Disposition Note**: schedule.boundThreadId is stored by the check. A takeover is unfinished while a former lead exists and that field is not the current lead. Every group command points to the check until then, and the special case for bootstrap is deleted.
- **Codified**: `I-3` | guard=`Take over a busy session, stop after the deletion, run only group submit: settle is returned and recovery ends with one schedule in the new window; a healthy re-entry returns no key (AC-8)`

### D8 [SHOULD_FIX] **[RECURRING]** — Receipt-only work can be committed without delivering a resume hint
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The receipt producer may run without delivery, and the design allows the implementation to rely solely on the receiving Dispatcher. In that case there is no receiving turn. A Worker can store a new publication or continuation after a confirmed pause and return successfully without any actor receiving the resume instruction.
- **Disposition Note**: While an operation exists, an actionable Worker receipt sends the existing Dispatcher wake even without --deliver. The Dispatcher gets the hint at its first group command. The Worker gets no schedule authority (Resume instruction, AC-3).
- **Codified**: `I-2` | guard=`A real Worker result without --deliver during an operation wakes the Dispatcher, and with --no-send returns the wake as a host call (AC-3, AC-4)`

### D9 [BLOCKER] **[RECURRING]** — The mandatory PR set omits PR-bearing result and continuation receipts
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — [slot3] The D9 disposition added result and continuation receipts and states that all URL-bearing records count. The notification schema shows a further URL-bearing record that the list does not name. If such a pull request is not linked to the Worker thread, a settled cross-repo task with an open pull request looks idle.
- **Rounds Seen**: 1, 4
- **Pattern**: The receipt scan determines delivery state, but the mandatory PR inventory names only pub-* receipts. Result and continuation sidecars can carry an independently recorded PR URL after the corresponding delivery stops being actionable. A newer completion can remove the flow's completedPublication pointer. Thread discovery is useful but does not satisfy the required cross-check against a surviving local URL.
- **Disposition Note**: notifications[].prUrl and published_pr_url of each existing worktree are sources, with or without a receipt. One reader collects them, only in a check without local work.
- **Codified**: `I-1` | guard=`Each URL source alone, including an acknowledged milestone and a worktree crState without receipt, blocks the pause while the pull request is open (AC-2)`

### D10 [SHOULD_FIX] — Unspecified wire contracts for shell KEY=value commands (queue-pending, record-patrol, status, show, enable), early CLI dispatch, and single-group board
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design mixes JSON-emitting t3-flow.py group commands with KEY=value-emitting t3-autonomous-state.sh commands without defining concrete wire keys or shell mechanics: (1) design.md:57 runs a post-lock hook on queue-pending under 'Attach autonomousPatrol' without specifying KEY=value output keys or closing inherited fd 9 before calling Python—emitting JSON on queue-pending stdout would break existing kv()/fields() parsers; (2) design.md:59, 61 do not name the exact additive keys for status (PATROL_STATE plus separate phase/recovery keys), show, enable (ALREADY_ACTIVE=1), record-patrol compatibility instruction, or worker T3_FLOW_DELIVERY_JSON stderr metadata; (3) design.md:47 puts new patrol-* and resolve-pending subcommands under t3-autonomous-state.sh without noting they must early-dispatch before the script's centralized flag loop, which otherwise rejects new flags with exit 2; and (4) design.md:58 says single-group inspection 'may' project recovery without committing whether group board attaches autonomousPatrol or how it avoids board's 20-task pagination limit.
- **Disposition Note**: An output table names each key. The new subcommands are forwarded before the shared flag loop, fd 9 is closed, and one hook after dispatch_group covers the board with an unpaginated local check.

### D11 [SHOULD_FIX] — Closed-schema omissions (pendingDecisions[], schedule), Markdown report truncation of earlier idle heartbeats, contradictory resolved-pending wording, and standalone bridge projection ambiguity
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Four schema and presentation details conflict with existing closed validators and report rendering code: (1) autonomous-state.schema.json sets additionalProperties: false on schedule and pendingDecisions[] items, yet design.md:10 lists optional schema extensions only at root and patrols[], omitting the resolution metadata required by resolve-pending (design.md:31) and replaced-schedule provenance (design.md:53); (2) t3-autonomous-state.sh:1785-1790 prints only the single last patrol ($pats->[-1]) in Markdown reports, so any idle heartbeat followed by an ordinary patrol disappears from the Markdown report, violating R-10; (3) t3-autonomous-state.sh:1762 unconditionally prints '（已安全暂停等待用户介入）' even when pendingDecisions[].status=='resolved'; and (4) design.md:61 adds normalized patrol state to view.session_row (which nativebridge/audit.py republishes directly) without specifying standalone session behavior or noting required contract doc updates in standing-rules.md and native-ui-bridge.md.
- **Disposition Note**: Resolution fields are declared. Heartbeats live in their own idleHeartbeats[] list, so patrols[-1] and PATROL_COUNT are unaffected. Resolved entries get their own wording, session_row is defined for standalone sessions, and both contract documents are named.

### D12 [SHOULD_FIX] — Live audit rendering has no idle-heartbeat presentation contract
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design specifies localized idle-heartbeat rendering for Markdown and offline HTML and only a normalized session-state field for the live panel. The live renderer currently formats every patrol row as ordinary patrol activity. Adding a new row kind and projecting it does not make the live panel distinguish an idle finding from a normal patrol.
- **Disposition Note**: The live panel has its own localized idle heartbeat block that reads the separate list and does not claim host confirmation.

### D13 [BLOCKER] **[RECURRING]** — Closing an idle group strands its paused schedule
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: The ordinary group-close path relied on the next hourly patrol to see ACTIVE=0 and delete itself. A paused schedule will never run that self-heal. The design covers explicit Autonomous disable and Coordinator retirement but leaves the supported group-close path without its cleanup trigger.
- **Disposition Note**: group close is refused at its entry point while the enabled session has an operation, and names the disable procedure. A running schedule keeps its existing self-heal, so ordinary closes are unchanged.
- **Codified**: `I-5` | guard=`group close, also with --force, is refused while an operation exists, also in a barrier race with a pause, and works after disable (AC-6)`

### D14 [BLOCKER] **[RECURRING]** — A Dispatcher resume has no defined handoff for confirmation or recovery
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — [slot1] The Round 2-3 dispositions for D14 (and D2's unsettled-pause path) delegated Dispatcher-to-Lead recovery to group notify with an operationId-derived notificationId without aligning to group_commands.notify's exact-digest, epoch-bound, and acked-outbox suppression semantics.

[slot3] The D14 disposition sends a failed enable to the lead through the group notify milestone. The revision then tied both reasons for that message to one ID per operation, so the handoff can already be used up when it is needed. Reachable trace: (1) the lead's pause op1 is unsettled, a Worker receipt arrives, and the Dispatcher sends the op1 milestone, which is acknowledged on delivery. (2) The receipt has been consumed when the lead runs the check, so the answer is idle_paused and op1 stays. (3) Later a human-direct continuation wakes the Dispatcher. It gets `resume`, and the enable call fails or answers task_not_found. (4) The Dispatcher 'does the same', but the op1 milestone is dropped. The schedule stays paused or absent with open work, and no patrol or message reaches the lead. The same happens if the lead's check after the first message ends with a host error and `observe`.
- **Rounds Seen**: 2, 4
- **Pattern**: The Dispatcher alone may receive a Worker-triggered resume hint. It executes the host call once and discards its result. A successful enable can leave the session showing idle_paused and later busy checks emitting another enable. A task_not_found response leaves an absent schedule with no next patrol, and the Dispatcher cannot reach the rebind instruction because only the lead submits the host result.
- **Disposition Note**: The Dispatcher makes no schedule call any more, which deletes the failed-enable path. The hook returns a complete notification with fixed text. Its ID is made of the operation, the epoch and the number of acknowledged ones, so a later need gives a deliverable message.
- **Codified**: `I-2` | guard=`Real group notify --deliver: acknowledge the first message, stop the lead, let another Dispatcher turn see work, assert a new deliverable message; repeat after bind-dispatcher --rotate (AC-5)`

### D15 [SHOULD_FIX] **[RECURRING]** — The PR inventory drops associations owned by a former lead or Dispatcher
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: A repository-wide open list provides state for PRs that can be associated with the group. It cannot recover the association for a PR linked only in a former owner's thread whose branch and URL were never recorded on a task. Ownership transfer does not close such a PR or move its thread link.
- **Disposition Note**: previousLeads of this group are read. Retired Dispatchers are not: they open no pull request, and the merges they run are recorded in pr.merge. I-6 names takeovers as part of the bound.
- **Codified**: `I-1` | guard=`An open pull request that is linked only to a previous lead blocks the pause (AC-2)`

### D16 [SHOULD_FIX] **[RECURRING]** — Existing host-stored prompts have no executable upgrade path
- **Status**: `optional` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Reopened**: `new_evidence` — The D16 disposition made the upgrade executable, but its condition rests on the claim that the list returns the stored prompt. That claim is not among the recorded measurements.
- **Rounds Seen**: 2, 4
- **Pattern**: The existing schedule stores its prompt text on the host. That prompt ends with record-patrol and does not instruct the lead to execute a returned command. Adding PATROL_CHECK_COMMAND to the last shell response does not establish that older schedules will invoke it. Conversely, reverting repository prompt text leaves an already updated host prompt calling the new CLI.
- **Disposition Note**: The lead updates the stored prompt in place at ALREADY_ACTIVE and at a status inspection. Rollback restores the stored prompt with the new code still installed, after rebind and enable.

### D17 [SHOULD_FIX] **[RECURRING]** — Resume hints repeat the expensive idle scan on the admission path
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: Every attached group response with an operation runs the full local snapshot. Reconcile enumeration already reloads every local-v2 flow and probes each recorded worktree. The proposed second flow read and full scan also run during exclusive pause preparation. A launch that already has an open command can therefore pay for historical task reads and external Git subprocesses before it receives its resume hint.
- **Disposition Note**: An open command, decision or outbox entry of the group record answers the hint at once. Flows are read once per scan, and worktrees are probed only to classify a publication receipt.
- **Codified**: `I-4` | guard=`With an open command the hint reads no flow record and no worktree, and a failing hint leaves the answer and exit code unchanged (AC-3)`

### D18 [BLOCKER] **[RECURRING]** — A rejected repeat preparation can discard recovery for a paused schedule
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 3
- **Pattern**: After the lead stops following a successful host disable, the session still has an intent and reports active. A later check with an idle observation and disabled host schedule misses the already-idle-paused row. It enters the new preparation path, overwrites the only operation, and removes it if a receipt appears before the final scan. The host remains paused, while subsequent admission commands stop attaching hints because the operation is gone.
- **Disposition Note**: patrol-check and patrol-confirm are merged into one command with one table over the reported schedule state. A paused schedule with an operation is settled and never prepared again. An operation is removed only when the host reported enabled or a new schedule is bound (I-2).
- **Codified**: `I-2` | guard=`A second check of an already paused schedule keeps the operation when a receipt arrives meanwhile (AC-4)`

### D19 [BLOCKER] **[RECURRING]** — Merged patrol-check table settles Paused to idle_paused even when PR evidence is missing, invalid, or invalidated by a changed snapshot digest
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The revised digest check catches a publication that reaches group or flow state during the pause call. A workflow-state patch can record an open PR in crState before any publication sidecar exists. The declared digest can remain identical, allowing the final scan or the pause confirmation to accept the earlier zero-PR observation.
- **Rounds Seen**: 4, 5
- **Pattern**: Merging patrol-check and patrol-confirm into one transition table defined "Work" at design.md:84 as "local work, a linked open pull request in the file, or unreadable local evidence"—intentionally excluding missing, invalid, stale, or digest-mismatched PR evidence so a schedule-only reply to schedule_task(enabled=false) would pass Row 6. Row 10 explicitly catches "no local work, pull request evidence missing or invalid" for Enabled, but there is no equivalent row for Paused. Consequently, Row 6 (Paused | present, no work -> idle_paused) fires whenever local work is zero and openPullRequests is unknown/null: (a) if a Worker publishes a PR and the Dispatcher reconciles it into settledPublications[] and acks the milestone while schedule_task(enabled=false) is in flight, local work returns to zero while the snapshot digest changes and a new open PR exists, yet confirming with the schedule-only reply marks idle_paused; (b) if a settlement or bootstrap patrol-check on a Paused schedule receives truncated, stale, errored, or omitted PR pages, Row 6 still marks idle_paused without proving zero open PRs—violating R-1, R-3, and I-1.
- **Disposition Note**: Without local work the snapshot digest also covers the recorded pull request URLs and head branches from the one reader, including worktree crState and its read errors. The final scan and the schedule-only settlement therefore use the same inputs as the pull request evidence.
- **Codified**: `I-1` | guard=`A real workflow-state patch adds a published URL as the only trace, once before the final scan and once between the pause call and its check: the first withholds the pause, the second asks for fresh evidence (AC-4)`

### D20 [BLOCKER] — Settlement can issue a fresh pause during failure recovery or rollback
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: The same transition accepts a host result and decides whether to start a new pause. An enabled schedule with five zeros reaches the pause row even when the caller is settling a failed pause or restoring an enabled schedule before rollback.
- **Disposition Note**: The request has a purpose. After a returned host call it is settle, which never leads to a pause. The rollback sends the previous prompt and enabled: true in one update and then only settles.

### D21 [SHOULD_FIX] — Hooking patrol.attach in t3-flow.py after dispatch_group cannot resolve groupId for stdin group submit when outbox is null
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: design.md:127 places patrol.attach once in scripts/t3-flow.py after group_cli.dispatch_group returns. However, group submit (--file - or --decision -) accepts JSON on stdin (communication/group_cli.py:69-70,305-327) with no --group CLI argument, consuming stdin inside dispatch_group. Meanwhile, group_commands.submit (communication/group_commands.py:114-115,209-235) omits groupId from the returned command entry and returns outbox=None both when awaitingDispatcherBind is true and on idempotent replay of an open command whose outbox was already acked (with no delivery key unless --deliver/--no-send was passed). Once dispatch_group returns to scripts/t3-flow.py:679, neither args nor res contains groupId and stdin cannot be re-read, so patrol.attach silently misses resume hints on those submit paths.
- **Disposition Note**: The hook runs at the end of group_cli.dispatch_group, where the group ID of every form is known.

### D22 [SHOULD_FIX] — A rebind that starts from idle_paused is still classified as a settled pause
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: [slot3] Settled is defined only by `patrolState: idle_paused`. The row for an absent schedule changes the operation kind to `rebind` and its lead to the current one, but does not state a change of patrolState. After an idle pause whose schedule was deleted, the record then has kind `rebind`, patrolState `idle_paused` and the current lead. That meets both conditions of the `resume` form, so the hint asks to enable an ID that the design has just proven absent.

[slot1] design.md:36 states that patrolOperation "is settled while patrolState is idle_paused, and unsettled otherwise," while Row 4 (design.md:90) transitions patrolOperation.kind to rebind without altering patrolState. If an idle_paused schedule is deleted externally and Row 4 writes kind='rebind' while leaving patrolState='idle_paused', a literal implementation of line 36 treats rebind as settled—causing status (design.md:137) to omit PATROL_OPERATION=rebind and risking patrol.attach treating it as settled unless kind == 'pause' is also checked.
- **Disposition Note**: The rebind row writes patrolState active, so a rebind is always unsettled and never gets the enable call.

### D23 [SHOULD_FIX] — An explicit Autonomous status request has no recovery path for host-only work
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: A paused schedule cannot observe a reopened linked PR on its own. The new status procedure only uses the schedule read to upgrade stored prompt text. Group answer hooks check local work, so they cannot cover the case where this PR is the only new work.
- **Disposition Note**: The status step of the skill runs the check when the session is idle_paused or has an operation. The shell status and report stay free of side effects.

### D24 [SHOULD_FIX] — Verify Dekker write-before-read interleaving, group-close serialization, and fd 9 release under real subprocess flock barriers
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 4
- **Pattern**: The settled lock and concurrency contracts—patrol-check holding autonomous_session (rank 1) -> group (rank 3, LOCK_EX) to write intent before the final local snapshot, Worker result writing its receipt before reading the session in _emit_worker_delivery_meta, group close checking the session under group (LOCK_EX) to serialize against pause, and queue-pending closing fd 9 before launching the Python helper—are sound in design but cannot be proven by further design review. Real lock-rank enforcement, atomic rename visibility, and fd 9 release must be proven via subprocess barrier tests.
- **Disposition Note**: Keep these barrier tests in the mandatory AC-4/AC-6 Red-to-Green suite classified in tests/test_observation_isolation.py.

### D25 [SHOULD_FIX] **[RECURRING]** — Group identity does not identify the actor for role-specific hints
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The revision removed identity-free reads from the hint surface, but retained an identity-free write in the lead row. The native bridge example does not establish a fallback caller without an agent. The existing bridge composes the instruction to the lead, which then submits the command.
- **Rounds Seen**: 5, 6
- **Pattern**: The hook can resolve the selected group, but the proposed behavior also depends on whether its caller is the lead, the current Dispatcher, or a Worker. The normal board and read-only reconcile entrypoints can be invoked with identical arguments from any of those threads.
- **Disposition Note**: Only a submit with --lead, which the command verifies, gets the enable call. Without it the answer points to the check, which refuses everyone except the lead. This also works with no Dispatcher bound. The wrong statement about the native bridge is corrected.
- **Codified**: `I-3` | guard=`Both submit forms from standard input, with a matching --lead and without it: unchanged admission, the enable call only for the verified lead, and a check that the lead can run and another thread cannot (AC-3)`

### D26 [BLOCKER] — A publication recorded only in the worktree can arrive after the final scan without waking the lead
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 6
- **Pattern**: The expanded digest detects the new PR URL only on a subsequent read. The workflow-state patch that records the URL has its own lock and emits no wake. The pause protocol supplies a wake only after a later Worker receipt. If the patch lands after the final scan, the publisher stops before the receipt, and the lead stops after the successful pause call, the open PR is in authoritative local evidence and the paused schedule has no automatic recovery trigger.
- **Disposition Note**: Proposed resolution, submitted for the user's decision: the limit is stated in the design instead of adding a hook to the publication path. A command-driven task stays open until its receipt (groups.py task_is_open, references/delivery.md:21-24), so the gap needs a hand-continued finished task and two turns that both stop within one short window. The pull request exists on the host before crState is patched, so a hook there would only narrow the gap. An earlier review round accepted the same limit for a pull request that is reopened only on the host.

## Implementation checks

- [ ] D24 [SHOULD_FIX] {"entrypoint":"bash plugins/t3-workflow/scripts/t3-autonomous-state.sh (patrol-check, queue-pending) and python3 -B plugins/t3-workflow/scripts/t3-flow.py (result, group close, group submit)","expected":"Zero lock_rank_guard violations or flock deadlocks; in (1) either pause returns busy or Worker stderr/transport delivers Dispatcher wake; in (2) either group close succeeds and pause refuses closed group, or pause writes intent and group close refuses naming disable; in (3) queue-pending exits 0 and emits PATROL_HINT_JSON with fd 9 released.","invariant":"I-2 and I-4: pause writes intent under autonomous_session -> group(LOCK_EX) before scanning; concurrent Worker receipt either blocks pause or sees intent and wakes Dispatcher; concurrent group close either commits before pause (causing pause refusal) or sees intent and refuses close; queue-pending closes fd 9 before calling the Python helper without lock deadlock.","scenario":"Run barrier-synchronized subprocesses interleaving (1) patrol-check pause final scan against Worker result without --deliver, (2) patrol-check pause against group close --force, and (3) queue-pending on a session with an active patrolOperation."}
- [ ] D9 [BLOCKER] {"entrypoint":"t3-autonomous-state.sh patrol-check --group --target-ref --session --lead, first without and then with --file","expected":"The first answer requires pull_request_read for that URL. With state open in the file the answer is busy, names openPullRequests, and returns no pause call.","invariant":"Every pull request URL that a group-owned record carries is part of the required observation, whatever kind of record holds it.","scenario":"An otherwise idle group has one settled remote-legacy task. The only trace of its open pull request in another repository is prUrl in a delivered milestone, and the thread listing is empty."}
