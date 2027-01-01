# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`
- **Effective PRD**: `54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`4ae90bfa4fd0fcd0d424a59a7232f11bd5f12d6238504774521adaf72929af94`, prd=`54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`358c2c06b687052ad255720abc62ca23a313530f8ff45c1da72a609b700c4ac1`, prd=`54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`5a05fdd963080c88e32fba67f44190b3db963e0fe39da08cb5ffcc798130ee10`, prd=`54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`20868fb33a99c3c6cc1216734fc8947a5bfcfa49968cb0fecc094c85a7e9f471`, prd=`54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`6e53151344246642e32ddecc74642280c90f250f5f7b22b2e0a7f46a38694217`, prd=`54af78d0f2218354b6f8a3a2af8c89d9b83c7ea7957658e4d65c18e59c46813e`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Quiet-stall anchor collapses to startedAt when activity flips to running before UTC passes lockWaitExpiresAt
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The activity flip case is fixed for a valid heartbeat pair. A parseable expiry without lastLockWaitAt can now become the quiet anchor even in a running watch and defer the finding indefinitely.
- **Rounds Seen**: 1, 2
- **Pattern**: Gating lock-wait protection on activity=='lock-wait' while excluding non-expired lockWaitExpiresAt from quietBase breaks parity with P1 RunWatch monotonic transitions and causes an immediate false-positive test_gate_run_stalled when monotonic time expires slightly ahead of UTC.
- **Disposition Note**: Codified I-33: require lockWaitExpiresAt to be paired with valid lastLockWaitAt (rejecting unanchored expiry as invalid_watch_heartbeat) while keeping activity-independent quiet protection and quietBase inclusion for validated pairs.
- **Codified**: `I-33` | guard=`test_quiet_stall_requires_paired_heartbeat_and_survives_activity_flip`

### D2 [BLOCKER] **[RECURRING]** — Diagnostic notificationId omits actionable state discriminants, causing group notify payload conflicts or suppressed escalations
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Phase and status distinguish changes to the termination marker. They do not distinguish an inspection-only observation from a later observation that permits settlement of the same marker. Termination precedence also suppresses a separate stale-run notification.
- **Rounds Seen**: 1, 2
- **Pattern**: Hashing only (group, epoch, task, request, Worker run, gate run, code) into notificationId while relying on group_commands.notify's strict full-payload digest check causes either ValueError('conflicting notificationId') or silent suppression whenever an actionable condition escalates under the same 7-tuple.
- **Disposition Note**: Codified I-34: added terminationRecoveryClass (group_ended_settle|owned_live_killable|unknown_inspect) and abortEligibility to notificationId and deterministic summary discriminants.
- **Codified**: `I-34` | guard=`test_diagnostic_notification_id_tracks_recovery_eligibility_and_replays_idempotently`

### D3 [BLOCKER] **[RECURRING]** — Local environment matching against group.environment='local' is unspecified and will reject real T3 host t3_thread_read headers
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new parser rejects numeric and structured environment values in the answer arguments. A persisted flow with host set to false or 0 still becomes the local sentinel before validation, so a fresh local thread_not_found can establish gone for an unverified route. A nonempty object or integer can instead raise during indexing and interrupt the scan.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Requiring supplied environment and worktree identities to match local scope without defining how literal 'local' in group['environment'] / flow['host'][0] relates to args.environmentId and thread['link'] causes verbatim comparison to reject every real local T3 thread read.
- **Disposition Note**: Updated I-35 to validate rec['host'] container shape (absent/None or non-empty list) BEFORE indexing, returning advisory invalid_environment_value for malformed containers/elements while continuing worktree-only checks.
- **Codified**: `I-35` | guard=`test_local_environment_matching_with_lead_link_anchor_and_args_env`

### D4 [SHOULD_FIX] **[RECURRING]** — Strict latestRunId equality hides orphaned tasks and paused-task/multi-turn orphans whose idle Worker has a later run
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The positional Later branch expressly permits absent effective ordinals, but its required page validation prescribes strict numeric comparisons without defining how to validate those rows. The latestRunId check also rejects any higher-ordinal row even when the host has cancelled a queued turn before it started and moved latestRunId back to the last started run.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Requiring latestRunId == rec['run'] rejects valid idle headers whenever a subsequent human-direct or follow-up turn ran on the Worker thread without updating rec['run'], creating silent false negatives for both orphan_running_task and paused-task test_gate_run_orphaned. An evidence-freshness guard is written as equality with the bound run. It rejects stale snapshots from before the bound run, but also valid fresh snapshots from after it.
- **Disposition Note**: Updated I-36 to cross-check every comparable ordinal pair while letting opaque rows without ordinals contribute via newest-first list position, and to permit positively identified cancelled-before-start rows above latestRunId while rejecting any newer started or active row.
- **Codified**: `I-36` | guard=`test_run_order_matrix_is_mutually_exclusive_and_rejects_contradictions`

### D5 [SHOULD_FIX] **[RECURRING]** — Worktree ownership verification risks breaking I-31 fail-soft and double-counting unreadable state across worktree_probe_error and test_gate_probe_error
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The in-memory ownership helper fixes the second scan, but the stated invariant still covers commands that abort before entering drift. The promised sole worktree error for a non-object state root also requires a reader change.
- **Rounds Seen**: 1, 2
- **Pattern**: Instructing reuse of existing grouped identity and checkout rules without isolating them from groups.verify_task_identity's strict=True full-directory rescan and state.check_checkout's populated-record assumptions violates I-31 when a sibling group file is corrupt or rec is empty, and leaves the boundary between worktree_probe_error and test_gate_probe_error ambiguous. A new error code overlaps an existing code for the same root failure.
- **Disposition Note**: Codified I-37: scoped sibling-group fail-soft to watchdog and post-selection drift/ownership (preserving board/reconcile strict selector contract) and fixed _read_worktree_state_readonly to treat non-object JSON roots as a single worktree_probe_error.
- **Codified**: `I-37` | guard=`test_sibling_corrupt_group_scope_and_non_object_state_root_single_error`

### D6 [SHOULD_FIX] — Localized unreadable receipt uncertainty lacks a defined drift code and ADVISORY_DRIFT classification
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Requiring drift to 'report uncertain evidence for that task' when a potentially matching result or continuation sidecar is unreadable, without naming a drift code in the taxonomy or sidebar/records.py:ADVISORY_DRIFT, creates an uncontracted output code that could silently become a sidebar/retirement blocker.
- **Disposition Note**: Added explicit advisory drift code orphan_receipt_uncertain to the drift table, sidebar/records.py:ADVISORY_DRIFT, reconcile diagnostics, and watchdog-template.md.

### D7 [SHOULD_FIX] — A P1 claim can age past an execution deadline before execution starts
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design uses the claim timestamp as a quiet and wall anchor for a present watch with no execution start. P1 writes exactly that shape before attaching and starting the command. The pending-claim grace applies only to Worker-dependent findings, so a delayed launch can be reported as stalled or timed out while its execution timers have yet to start.
- **Disposition Note**: Distinguished unconfirmed pre-execution P1 claims (watch present without executionStartedAt) from started execution deadlines, adding 120s unconfirmed_claim_overdue probe error while keeping legacy_estimate strictly for watch=None.

### D8 [SHOULD_FIX] **[RECURRING]** — A result can suppress an orphan even though reconciliation rejects its predecessor
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `revision_induced` — Reusing the legacy adapter fixes the positive nested-request case. The corresponding negative case reaches an exception instead of returning a nonmatching tuple, so directly implementing the stated comparison can abort either scan pass.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The proposed lifecycle classifier checks result rejection and request state. It does not check a result's explicit predecessor run or receipt. The design requires predecessor matching specifically for continuations, leaving an on-disk result with the current request and Worker but a mismatched predecessor eligible to suppress the orphan.
- **Disposition Note**: Add the nested-only stale request scenario to the I-38 guard alongside the positive nested legacy case.
- **Codified**: `I-38` | guard=`test_partial_or_mismatched_predecessor_result_never_suppresses_orphan`

### D9 [SHOULD_FIX] **[RECURRING]** — Replayed raw input can look fresher than the Worker state it describes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Raw replay is excluded, but assembling a multi-answer envelope at the last capture or export time can still refresh the first answer. The stated zero-to-120-second age interval also disagrees with the accompanying five-second future-skew wording.
- **Rounds Seen**: 1, 2
- **Pattern**: Invocation time for raw stdin and modification time for a copied file can make an old idle answer pass the freshness window. A later human-direct turn can run while the same request and bound run remain on disk. An old answer then still matches latestRunId, and rereading the flow and sidecars cannot distinguish it from a fresh answer before the new turn publishes.
- **Disposition Note**: Codified I-39: added per-answer observedAt (or single-answer envelope, or conservative oldest-capture batch timestamp before first read) and unified freshness interval [-5, 120] seconds.
- **Codified**: `I-39` | guard=`test_per_answer_observed_at_prevents_batch_timestamp_refresh_and_enforces_skew_bounds`

### D10 [SHOULD_FIX] — Repeated sorted scans can permanently skip process proof for later tasks
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Each command starts a new five-second work budget. The existing scan visits tasks in sorted order, and the proposed one-second snapshots can consume the budget on the same early tasks every time. The remaining tasks retain timing coverage but can repeatedly miss the process proof required for a stale-run finding.
- **Disposition Note**: Prioritized explicitly requested --task in group board probe budget and documented group board --group <G> --task <T> --json as scoped read-only retry on probe_budget_exhausted.

### D11 [SHOULD_FIX] — No recovery path for an available Worker interrupted before it finished or reported
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Recovery branches cover finished-but-unpublished work and a deleted Worker, but omit the unfinished-work outcome that the detector is built to find.
- **Disposition Note**: Added complete 5-cell recovery matrix for orphan_running_task including available Worker interrupted/failed/cancelled/completed with unfinished work and no report.

### D12 [SHOULD_FIX] — Manual argparse.Namespace callers of group_cli.dispatch_group omit new optional CLI attributes
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: Direct attribute access (args.thread_observations or args.list_thread_reads) in group_cli._dispatch breaks existing unit tests that bypass argparse by instantiating argparse.Namespace with only pre-existing fields.
- **Disposition Note**: Use getattr() with safe defaults whenever extending existing subcommands in group_cli._dispatch that have unit tests constructing argparse.Namespace directly.

### D13 [SHOULD_FIX] — Synthetic headers do not prove the deployed idle-Worker capture path
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The design deliberately requires explicit activeRunId and pendingRequestCount and positive latest-run coverage. It also leaves deployed compact read field coverage unverified. A fabricated positive fixture can pass even when the actual scheduled or Dispatcher caller receives a shape that always degrades to unknown.
- **Disposition Note**: Use a host-captured idle fixture for the positive path and keep omitted-field fixtures for fail-closed behavior.

### D14 [OPTIONAL] — Sidebar and retirement scans pay for process probes whose findings they discard via ADVISORY_DRIFT
- **Status**: `optional` | **Disposition**: `optional-noted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: Calling drift.compute_group_drift from sidebar/records.py:_drift_work incurs up to the 5-second ps -A probe budget and extra git worktree checks on every Dispatcher turn end (t3-sidebar.py idle) and retirement preflight even though every new managed-run code is discarded by ADVISORY_DRIFT. A shared scan gains a costly diagnostic, and one caller filters out every result of it.

### D15 [SHOULD_FIX] — Git environment sanitization does not cover the state-file lookup
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: The checkout identity is resolved in a sanitized Git context after the state file has been selected in a separate, unsanitized context.
- **Disposition Note**: Codified I-40: strip inherited GIT_* overrides in _read_worktree_state_readonly and _read_worktree_head_readonly matching state.py:13-28 and bind initial read + final reread to that canonical path.

### D16 [SHOULD_FIX] **[RECURRING]** — An unreadable archived result can hide a current orphan
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Actual revised results end in a hyphen and eight payload-digest characters, rather than -r<N>. An unreadable current revision such as result-<group>-<task>-req-1234abcd.json can be mistaken for the baseline of request req-1234abcd and excluded from uncertainty when the active request is req. Treating real revisions as unparseable preserves the original archived-revision false negative.
- **Rounds Seen**: 4, 5
- **Pattern**: Readable receipts are filtered by request generation, while unreadable receipts can suppress the orphan using only the group and task filename prefix.
- **Disposition Note**: Updated I-41 to check active_req's baseline and <8hex> digest-suffixed revision slot first using continuation.py:59-79 helpers, excluding only unreadable result-* files that unambiguously belong to another request generation.
- **Codified**: `I-41` | guard=`test_unreadable_archived_result_does_not_hide_current_orphan`

## Implementation checks

- [ ] D12 [SHOULD_FIX] {"entrypoint":"plugins/t3-workflow/communication/group_cli.py:dispatch_group (reconcile/board/watchdog branches) exercised by tests/test_stale_run_review_unit.py","expected":"dispatch_group succeeds with identical return value and side effects as before (no AttributeError) when new optional flags are absent from the Namespace, while still rejecting non-empty thread_observations on reconcile write forms.","invariant":"group_cli.dispatch_group must tolerate direct argparse.Namespace callers that omit newly added optional CLI attributes (thread_observations, list_thread_reads) without raising AttributeError.","scenario":"Invoke group_cli.dispatch_group(repo, args) with a manually constructed argparse.Namespace for group_op='reconcile' (or 'board'/'watchdog') that does not set thread_observations or list_thread_reads, matching tests/test_stale_run_review_unit.py:349-366."}
- [ ] D13 [SHOULD_FIX] {"entrypoint":"The installed group watchdog and read-only group reconcile commands consuming a saved t3_thread_read response through the documented capture workflow.","expected":"The captured idle response produces the same scoped orphan finding through both readers. The response lacking required evidence produces no Worker-dependent finding, and worktree diagnostics remain available.","invariant":"The supported Worker read path must be shown to furnish the positive idle evidence required by the diagnostic predicate.","scenario":"Capture a completed idle Worker with a bound request and no receipt on the supported in-thread host path. Exercise the captured response and a companion response with a required liveness field omitted."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"Read-only group watchdog, group board, and group reconcile through the shared receipt check in the initial scan and final reread.","expected":"The legacy resolver's refusal is handled as a stale receipt for that item. The current orphan finding is emitted when the remaining predicate holds, and the scan continues.","invariant":"A refusal from the authoritative legacy predecessor resolver cannot suppress the current orphan or escape the read-only scan.","scenario":"Use a readable legacy result with matching group, task, and Worker identities, no prior fields, and only a nested event.request naming an archived generation. Supply a fresh idle observation for the current generation. Repeat with the legacy result arriving between the two scans."}
