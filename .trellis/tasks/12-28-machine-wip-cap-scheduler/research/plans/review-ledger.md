# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`
- **Effective PRD**: `e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`0b6c090145314d8c0c3a49c2a225407e5350cdb7d74d6ff215c4add2a01ebd3d`, prd=`e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`b2e316a1f51108596194a2fc008be449f57db82c0857cacbb27f7652354a5b36`, prd=`e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`eb191ca7d884b3ce336ee1c96d309fa5b8f1506e42a40966b5807ee406c4d2c5`, prd=`e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`aa51142dc4e73b296bbccbc9e3d62b85f70c908fd8c69604809edefdb30319f2`, prd=`e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`8835e5f67bf4a6f05c5cf6f46adbc7cd5103eb8011d3fe09171f8297e1b5bb37`, prd=`e3b1f8d379cac60951494c7b22c15f04e6f06ac12dfc2cd2d37243369fd7649d`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Mandatory independent wake-recovery schedule has no valid owner thread and conflicts with Coordinator retirement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Ticket-first arming covers the first registration and a lost registration reply. It leaves a gap when the last ticket changes representation from an offer to an unpublished reservation. The scheduler already has a running trigger in this scenario, so the failure does not follow solely from PRD F-1.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: [slot1] The design requires a verified bounded host recovery schedule before enabling unattended queueing and states `Use a stable recovery owner that can still scan the registry when a target Dispatcher closes, dies or rotates` and `Remove only the scheduler-owned registration when its work is drained`, making this a release gate (`cannot pass unattended acceptance`). However, the architecture has no daemon (PRD F-1), Kerrigan is optional (`docs/agent-architecture.md:77`), and every existing `schedule_task` integration binds to a specific thread (`bindToCurrentThread: true`, `boundThreadId`). Binding the recovery schedule to a Dispatcher fails when that Dispatcher closes, dies, or rotates (and `t3-branch-dispatcher/SKILL.md:19` does not even list `schedule_task`/`list_scheduled_tasks`/`delete_scheduled_task` in its ACP fallback). Binding it to a Coordinator thread triggers `retirement/preflight.py:39, 165-169`, which raises an un-waivable `schedule_unknown` blocker for any schedule bound to the Coordinator that is not owned by an enabled autonomous session, breaking `$t3-coordinator-cleanup`. Conversely, if an unbound schedule (`bindToCurrentThread: false`, `boundThreadId: null`) is intended, the design omits its execution context (project/CWD/plugin-root resolution), singleton deduplication across concurrent Dispatchers/repos, and cleanup authority. || [slot3] The design makes unattended liveness depend on 'a bounded host recovery schedule or durable host continuation' run by 'a stable recovery owner', but never selects either. Scripts cannot call the host, so an agent must create the schedule, and the design does not say which agent does so or which thread or project the schedule posts to. It also does not say what prepare does at full capacity when no trigger is verified. Queueing then can strand the ticket, admitting breaks the cap, and refusing is a third outcome that the design does not define. Reporting wake_recovery_unavailable is a diagnostic, not an admission rule. Registration must also precede the first durable waiter, yet prepare discovers that it must queue while it holds the group and task locks, where no host call is allowed.
- **Disposition Note**: An unconfirmed reservation keeps the key and sequence of its ticket and stays a recovery obligation. The drain predicate includes it, and the tick returns it to its ticket or confirms it under the origin lock. The arming call is repeated only by answers that queue or wake, and the arming states are derived.
- **Codified**: `I-10` | guard=`tests/test_wip_recovery.py::test_drain_keeps_unconfirmed_reservation`

### D2 [BLOCKER] **[RECURRING]** — Unattended recovery cannot restore a dead Dispatcher
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The attention message reaches an authorized owner, but the previously missing automated recovery path still has no defined outcome when that owner encounters an unresolved send intent.
- **Rounds Seen**: 1, 2
- **Pattern**: The recovery tick can retry delivery, defer a destination and collect observations. Those actions cannot restore the authority required to claim queued work or commit a pending result. If the destination Dispatcher dies before claiming the only waiting ticket, repeated ticks continue to resolve the same dead binding. Deferral lets other groups proceed while leaving that command stranded. Loss of the Dispatcher on the releasing side can also leave a completed run counted when its result sidecar still needs consumption.
- **Disposition Note**: An unmatched send intent does not stop the rotation. cross-repo.md section 10 already lets another Dispatcher find it: never replayed, marked reconcile_required by the replacement, lease counted, reported to the user, other work continues.
- **Codified**: `I-9` | guard=`tests/test_wip_recovery.py::test_rotation_with_unmatched_send_intent`

### D3 [BLOCKER] **[RECURRING]** — Legacy and declared cross-repo multi-turn lease lifecycle misstates binding and causes double-counting without a release boundary
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The per-send disposition fixes interruption and rejection of a steer. It does not establish an ordering between publishing a marked pause, applying the terminal observation, and admitting its resolution. The baseline allows the decision to be relayed independently and checks only that the decision is open and the task has a live lifecycle status when its resolution is dispatched.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: [slot1] The design reserves a lease in `group complete --status dispatched` for declared local `remote-legacy` (`worker-launch` and `worker-send`) and states `Bind through group remote-state`, while also stating that launch command completion does not prove the Worker ended and that a legacy notification or state change cannot release the lease without correlated terminal evidence. In the codebase, `group remote-state` is called only once after `worker-launch` (never for `worker-send`), does not require a run ID, and accepts only `running` or `awaiting_remote_recheck`. For `task.resolve` and `task.steer`, the Dispatcher never calls `group remote-state` and instead finishes with `group complete --status completed --worker-read FILE`, whose `_marked_run` helper checks only `status == 'completed'` without verifying thread `idle`. Furthermore, `task.steer` is allowed while the Worker is live without any prior `decision.required`, and `design.md` defines neither a CLI observation/release boundary for `decision.required`/terminal pauses on `local-direct-legacy` and declared local `remote-legacy` nor a lease handoff/reuse rule when a live cross-repo Worker receives `task.steer` or `task.resolve`. Consequently, the launch lease remains held when `task.resolve` or `task.steer` runs `group complete --status dispatched`, causing one live Worker thread to hold two or more simultaneous WIP slots and leaking the launch lease until settlement. || [slot2] The plan binds legacy leases through group task-state or group remote-state and then relies on exact terminal evidence for the stored run. Those interfaces store task-level runtime fields. They do not establish that the supplied run was started by the particular admitted request. After a lost reply, a stale read can identify the completed predecessor run on the same Worker. Treating that run as the new lease's binding would allow it to be released while the admitted continuation is active or pending. || [slot3] The design requires an 'exact terminal observation' to release legacy and local cross-repository leases and to recover runs that ended without a result. It never defines the operation that accepts this observation, who may submit it, or which fields prove the exact admission, thread, run, terminal status and idle state. Existing commands cannot fill the gap. For direct legacy and cross-repository work this is the normal end of every run, not only a recovery case.
- **Disposition Note**: Only a steer into a verified live run joins a lease. A resolution is refused before its send intent until the paused run is observed as ended, then it takes its turn in FIFO order. Per-command states are replaced by one release predicate over the existing sendIntentAt, sendIntentBy and marker of the group command.
- **Codified**: `I-7` | guard=`tests/test_wip_marked_modes.py::test_resolution_waits_for_release_and_fifo`

### D4 [BLOCKER] **[RECURRING]** — A provably unpublished cross-repository send can become unrecoverable
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The plan writes the existing one-shot send intent before moving the lease to prepared, then recovers by publishing the same request while preserving the original send-intent window. A crash after the group write and before prepared can leave a request that the scheduler knows could not have been rendered. If recovery runs after rotation or expiry, the renderer still rejects the preserved intent. Marker reconciliation cannot find a run that never started, so a counted lease and an authorized command can remain stranded.
- **Disposition Note**: Removed the separate prepared phase. The origin commit with the send intent is the only publication barrier, for old and new renderers. A reserved lease without that intent is provably unsent and is reused with a fresh intent. The class became recurring through the step-back proposal, so its guard is recorded here. The design is unchanged.
- **Codified**: `I-1` | guard=`tests/test_wip_marked_modes.py::test_send_crashed_before_intent_is_executable_after_rotation`

### D5 [SHOULD_FIX] — Release rule omits the counted Stage 1 run of an ordinary single-track task
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Admission counts implementation-authorized ordinary single-track transitions, which include Stage 1 launches and Stage 1 plan approvals. The release section enumerates stage.completed only as 'releases the counted Stage 2 run'. An ordinary single-track Stage 1 run is neither direct nor Standard, so it must end with stage.completed at Stage 1 and never with task.completed. An implementation of the written rule keeps that lease after the run has ended.
- **Disposition Note**: Release is defined by lease and exact run for every terminal event of every stage and tier. I-8 with a table test.

### D6 [SHOULD_FIX] **[RECURRING]** — Ungrouped v1 and coordinator-owned tickets have no wake destination
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new route and offer fence cover normal v1 wakes. They neither specify how raw non-shared admission resumes nor preserve a wake target for either coordinator-owned route after repair.
- **Rounds Seen**: 1, 2
- **Pattern**: The design gates ungrouped v1 tasks and participating non-shared-legacy paths, so both can enter the queue. Its only routing rule resolves an immutable group scope and then 'its current Dispatcher and epoch'. These tasks have no group, Dispatcher or epoch. Their owner is the coordinator thread. The offer identity, the epoch-bound claim and the stale-epoch rules are therefore undefined for them.
- **Disposition Note**: Removed the raw admission command. Raw non-shared cards have no shared record and are a named limit under PRD R-2. V1 tickets replay the same prepare, and the index keeps v1 owners so that repair can wake them.
- **Codified**: `I-9` | guard=`tests/test_wip_flow.py::test_v1_waiter_resumes_after_wake_and_repair`

### D7 [SHOULD_FIX] — Frozen input digest does not exclude host inputs that change while a task is queued
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: A repeated request keeps its place only if it has 'the same input digest', and an intent is replaced 'only after authoritative invalidation'. The design does not say which inputs the digest covers. A resumed Dispatcher legitimately supplies a new HOST batch ID, a new observed selection and possibly a changed model configuration. If these are included, the resumed request conflicts with its own ticket. No authoritative event invalidates that ticket, because the command and predecessor are unchanged.
- **Disposition Note**: Removed the input digest. The key is the command ID or predecessor receipt, which is already immutable. Epoch, batch, selection and model configuration are validated fresh at claim. I-3.

### D8 [BLOCKER] **[RECURRING]** — Damaged-registry repair contract deadlocks because no machine-wide repository index exists while cap=0 is blocked
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — A valid mirror preserves attribution and order. When both data files are missing, the storage table directs ordinary admission to initialize an empty store even if the stable lock still exists and managed work is live. That bypasses the recorded override required by I-11. With an explicit override, a local cross-repository command can also have its already committed send intent rendered for the first time after the reset. The unchanged renderer checks the intent, sender, and age, but never re-adopts the lease that the reset removed.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Line 64 specifies that a damaged registry blocks new coding admission even when a ceiling is disabled (`0`), and that explicit repair `rebuilds from a proven inventory of origin records and host executions, carrying uncertain allocations forward. Keep admission closed when inventory coverage is unknown.` However, this architecture has no daemon and no machine-wide index of repositories (PRD F-1, F-5): group records (`t3-project-groups-v1/groups/*.json`) and flow records (`t3-flow-v1/*.json`) live strictly inside each repository's Git common directory. When `registry.json` is truncated or unreadable, the script cannot discover all repositories on the machine by itself. Because `design.md` does not specify what concrete input proves complete inventory coverage (such as paginated host `t3_project_list` and `t3_thread_list(settled: false)` snapshots, or an explicit operator-confirmed rebuild flag acknowledging out-of-band repos), no implementation can simultaneously obey `Keep admission closed when inventory coverage is unknown` and recover a truncated registry (violating PRD R-9's requirement for a documented recovery).
- **Disposition Note**: A durable initialized mark in the stable lock file separates first use from the loss of both files, so that loss needs explicit repair. One shared lease check is the last step of every command that can return a managed payload, including worker-launch and worker-send. It restores a missing lease in the current generation and returns no payload while the registry is damaged. Sender, age and no-replay rules are unchanged.
- **Codified**: `I-11` | guard=`tests/test_wip_repair.py::test_lost_store_requires_override_and_recounts_before_payload`

### D9 [SHOULD_FIX] — Existing multi-launch regression suites and launch-preference lenient_metrics contract are unaccounted for and will fail
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Three verified existing test and preference contracts conflict with the current design and are not addressed in `design.md`: (1) `tests/test_shadow_policy.py:58-97` (`test_every_brief_shape_stores_one_event`) prepares 20+ consecutive `small-direct`/`standard` coding tasks and `tests/test_shadow_policy.py:286-339` (`test_collection_failure_never_changes_prepare`) prepares 8 coding tasks under one `HOME` without ever consuming them, while `observation_support.py:134-140` overwrites `strategy.json` on each subtest without `maxActiveCodingWorkers` (re-applying default cap 3); (2) `tests/test_cross_repo_groups.py:485-540` (7 subtests) and `632-726` (6 subtests) share one `HOME` across all subtests, dispatch declared local cross-repo tasks in each subtest, and tear down via `group close --force` (plus direct `self.edit(gid, restore)` in `632-726`), which under `design.md:50` leaves 3+ orphan leases in `registry.json` and causes subtest 4+ to queue instead of persisting `sendIntentAt`; (3) `policy/preferences.py:106-112` and `tests/test_shadow_policy.py:322-336` require `t3-flow.py prepare` to tolerate an invalid or missing `metrics` field (`lenient_metrics=True`), whereas `design.md:23` requires validating configuration on admission without specifying `lenient_metrics=True`.
- **Disposition Note**: Admission uses the lenient_metrics launch read. The two unrelated fixture families set an explicit cap of 0 or a fresh HOME per subtest. Assertions and production code are unchanged.

### D10 [SHOULD_FIX] — Unspecified private v1 queued-input storage location risks poisoning strict directory scans in sidebar, cross-repo, and retirement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Line 20 states `Keep any necessary v1 inputs in the originating repository's private control area` without specifying a dedicated directory separate from existing control directories. In the codebase, `sidebar/records.py:114-129, 225` reads EVERY `*.json` file inside `<git-common-dir>/t3-flow-v1/` and validates it with `_check_flow()` (requiring `version in (1, 2)` and exact `digest([coordinator, task]).json` naming), and `communication/group_store.py:296-306` / `sidebar/records.py:218` similarly scan every `*.json` file in `<git-common-dir>/t3-project-groups-v1/groups/`. Any non-flow `.json` file placed in `t3-flow-v1/` or `t3-project-groups-v1/groups/` immediately marks `repository.unreadable`, causing `t3-sidebar.py idle`, `t3-cross-repo.py`, and `t3-coordinator-cleanup.py` to fail closed.
- **Disposition Note**: Removed stored v1 inputs. The coordinator repeats its own prepare after the wake, so no foreign file enters the scanned directories.

### D11 [SHOULD_FIX] — A lease whose Worker thread was deleted on the host can never be released
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: The only host evidence that wip observe accepts is a readable thread with a terminal run or a marked run and an idle flag. The design puts everything else under 'a running or unreadable thread ... releases nothing'. It does not distinguish a failed read from the host's definite answer that the thread no longer exists. If a user deletes a Worker thread before its result is consumed, no terminal status, message page or idle flag can ever be supplied. The other release routes are closed too: settlement needs a completed, idle cleanup run on that same Worker, and retirement classifies the Worker as retained instead of proving its end. The lease stays counted at any age, and three such deletions stop all coding admission on the machine at the default cap. This leaves I-9 (one recovery path for every transport mode) without an outcome for a normal user action.
- **Disposition Note**: wip observe accepts the closed host error thread_not_found for the exact recorded thread. Stage 2 calibration checks that a deleted thread has no active run. The outcome for the opposite result is stated.

### D12 [SHOULD_FIX] — Undeclared remote-legacy tasks have a locality requirement but no enforcement point, evidence or outcome
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: A remote-legacy task can be launched without a crossRepo target. That is the ordinary route for a linked machine today. The design says to 'require verified locality for a legacy route without a frozen target', but it names no command that performs the check, no evidence that proves locality, and no result when locality is unknown. The two gates it defines do not apply: group prepare-direct is only for local-direct-legacy, and the send-intent gate exists only for declared targets. The first plugin command that sees an environment is group remote-state, which runs after the host call and accepts any caller-supplied string. The implementer would have to choose between refusing a supported linked-machine route, counting it on the wrong machine, or silently skipping the rule. The limits listed in the next row do not name this mode either, although PRD R-2 requires naming every mode that cannot be enforced.
- **Disposition Note**: The locality requirement is deleted. Undeclared remote-legacy is a named route without enforcement or counting, and local work in another repository uses the declared crossRepo form.

## Implementation checks

