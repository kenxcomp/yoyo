# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`
- **Effective PRD**: `9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`d4f97599d28b32011d23fd38a0523dc7f5f7e618d775c5191514506e6f8b34e8`, prd=`9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`613ce3e409fb34a04f130cd9df11c5134e40b352fe66ccb58ce210fbf712bccc`, prd=`9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`cad6e94395feae734b9b1afa6444f0cf826cd7ab19479f64c244668b4d23fdb3`, prd=`9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`d03734f0e80cd085cca431c67950f093d900b9addf945eb3cbd63d743836d016`, prd=`9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`8725b1a77714da387db55ad746855c199d85688332fcb49c87cc71029717c223`, prd=`9555b1319aaf1357349604fa45d998d7785974e8248ce2a797de58b8b1532473`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Pause-fence and cancel_run callers deadlock or misclassify activeRun.watch.termination claims
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new storage-error report covers a surviving supervisor. If the supervisor dies after emergency signaling and before its retry commits, abort or successor admission can discard the unmarked claim without recording the timeout or requiring final-gate failure diagnosis. Describing the crash boundary leaves the PRD's durable managed timeout requirement unresolved.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: A new protected activeRun.watch.termination state blocks ordinary _clear, but stale_run.cancel_run / Gate.observe / pause_fence._finish are not routed through the marked-claim recovery contract or given termination witness members.
- **Disposition Note**: Added explicit outcome row for terminal-write lock failure after marker_committed==True (committed marker remains intact and recoverable via abort-run/pause_fence/older_run; runner emits persistenceError + stateConfirmation='unconfirmed' and exits 124) alongside the pre-signal emergency escalation boundary.
- **Codified**: `I-3` | guard=`Deterministic state-lock barrier tests covering both pre-signal emergency escalation and post-marker terminal commit failure, verifying durable marker recovery, lease handling, and exit 124.`

### D2 [BLOCKER] **[RECURRING]** — Ordinary output can end quiet-timeout protection while the guard is still queued
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The activity model treats any ordinary bytes from either stream as proof that lock waiting ended, even though the wrapper cannot attribute stdout/stderr bytes to the process that emitted the heartbeat.
- **Disposition Note**: Kept active lock_wait_until (150s freshness window) suppressing quiet timeout even when unattributed ordinary stdout/stderr bytes arrive, while still recording lastProgressAt and keeping wall-clock expiry unconditional (codified under I-5 after Round 4 step-back named D2).
- **Codified**: `I-5` | guard=`Fake-clock and CLI tests with 60-second heartbeat spacing, interleaved ordinary stdout/stderr output, and a shorter quiet limit confirming quiet protection survives and wall deadline stays unconditional.`

### D3 [BLOCKER] **[RECURRING]** — A blocked output reader can hide heartbeats and prevent a bounded CLI exit
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The two-second enqueue wait exceeds a valid one-second quiet limit. Continued destination progress can also delay reads repeatedly, since it keeps the queue in lossless mode. At shutdown, the five-second cap can discard a backlog while the consumer is still advancing, contrary to the byte-identical delivery guarantee. Drop-oldest accounting alone misses bytes abandoned at shutdown.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The existing pump reads child output and forwards it synchronously on the same thread; feeding the analyzer before each write protects only the chunk already read, and bounding only the new timeout report leaves competing synchronous stderr writes able to stall exit.
- **Disposition Note**: Capped full-queue reader wait at min(0.25s, quiet_limit/4) with a 1 MiB (256-chunk) queue so forwarding backpressure can never starve observation or trigger false quiet expiry even at quiet_limit=1s, and accounted for both queue-overflow and bounded-shutdown abandoned bytes in droppedBytes.
- **Codified**: `I-5` | guard=`Tests with quiet_limit=1s under slow forwarding capacity release and shutdown backlog exceeding the 5s drain cap asserting zero false quiet expiry, exact exit status, and complete droppedBytes reporting.`

### D4 [SHOULD_FIX] **[RECURRING]** — Concurrent external recovery settling a marked timeout causes the live runner to hit RunGoneError and exit 42 without diagnostics
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `regression` — A runner can freeze a timeout verdict, suspend before attempting its marker write, and resume after cancellation cleared the claim and reset archived the cancellation row. With no readable row and marker_committed false, the new claim-gone branch reports timeout and returns 124 even though cancellation won.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Both the live supervisor and external recovery can settle a marked timeout once the group ends, but settle_active_run only checks cancelledRuns before raising RunGoneError, causing the runner to print 'Nothing was recorded' and exit 42.
- **Disposition Note**: Restricted local claim-gone exit-124 fallback strictly to marker_committed==True or positively matched timeout record in readable state; when an unmarked claim disappears without a timeout record (cancel-before-marker followed by reset or ring eviction), preserve existing RunGoneError exit 42 without mutating successor state.
- **Codified**: `I-3` | guard=`Tests covering cancel-before-marker followed by reset and 20-row cancelledRuns eviction asserting exit 42 with zero successor mutation, alongside marker_committed==True external recovery variants returning exit 124.`

### D5 [SHOULD_FIX] **[RECURRING]** — Closed-schema contract for pendingFailureDiagnosis.timeout, failureHistory[*].timeout, and watch numeric bounds is underspecified
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The JSON Schema accepts integers of any magnitude under minimum: 0. The named Perl validator rejects decimal values longer than sixteen digits. max(0, int(v)) does not reconcile the two, and lockWaitedSeconds can reach that mismatch directly from a parsed heartbeat.
- **Rounds Seen**: 1, 2, 3
- **Pattern**: Closed JSON schema and Perl validator require exact 1-to-1 key parity enforced by automated tests, but timeout object fields, group outcome enums, and integer bounds are described only in prose.
- **Disposition Note**: Locked exact integer range parity 0..9007199254740991 (MAX_SAFE_INT = 2**53 - 1) across JSON Schema and Perl ($req_safe_nonneg_int / $req_safe_pos_int), saturating measured counters at write boundaries while omitting out-of-range optional parsed lockWaitedSeconds/lastHolderStalledPid without breaking heartbeat recognition.
- **Codified**: `I-5` | guard=`Schema and Perl validator boundary tests at MAX_SAFE_INT and MAX_SAFE_INT + 1 plus oversized 17-digit waited= heartbeat parsing verifying heartbeat recognition, quiet protection, and valid state persistence.`

### D6 [SHOULD_FIX] — Workflow reset can remove the only active timeout recovery record
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The recovery invariant covers run-level writers but omits t3-workflow-state.sh reset, which archives the entire state file under lock without checking activeRun.
- **Disposition Note**: Updated t3-workflow-state.sh check-reset contract so normal reset --confirm refuses non-null testGate.activeRun under state lock and directs operator to abort-run --kill, while --force explicitly overrides and preserves the archived state copy (I-6).

### D7 [SHOULD_FIX] — Status loses the timeout reason after the required diagnosis
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Timeout status is exposed via activeRun and pendingFailureDiagnosis, then moved to failureHistory, while t3-test-gate.py status exposes only failureHistoryCount.
- **Disposition Note**: Added bounded testGate.timedOutRuns[] (maxItems 20, unique by runId, symmetric with cancelledRuns) and exposed it in t3-test-gate.py status so finalized stalled/timed_out outcomes stay distinguishable after diagnosis and for planning runs (I-4).

### D8 [SHOULD_FIX] — Session isolation of unmanaged runs newly orphans the command on terminal hangup
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Moving unmanaged commands into start_new_session=True removes caller-group SIGHUP delivery, while _Launch only forwards SIGTERM and SIGINT.
- **Disposition Note**: Forwarded SIGHUP through _Launch.forward alongside SIGTERM/SIGINT when SIGHUP is not inherited as SIG_IGN (preserving nohup semantics), and documented unmanaged SIGKILL residual risk in test-scope.md (I-2).

### D9 [SHOULD_FIX] **[RECURRING]** — A wall expiry while still queued is recorded as a final-test failure with no queue attribution
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The guard can acquire its slot silently and exec Xcode, which can also remain silent through the deadline. That trace is identical to continued queueing before the next heartbeat. The revised guidance handles acquisition followed by ordinary output but still asserts active queueing in the silent case.
- **Rounds Seen**: 1, 2, 4, 5
- **Pattern**: Wall-clock expiry while still queued waiting for a build slot produces the same failure record and generic message as an execution hang without recording activity-at-trigger or accumulated lock-wait duration.
- **Disposition Note**: Made all lock-wait queue guidance strictly conditional (describing fresh heartbeats as recent queue evidence rather than proof of unacquired slot) so silent slot acquisition with no subsequent output and continued queueing produce identical calibrated conditional guidance.
- **Codified**: `I-4` | guard=`Matching fake-clock tests for continued queueing vs silent slot acquisition with no subsequent output asserting identical conditional guidance and inferred lockWaitProtectedMs labeling.`

### D10 [SHOULD_FIX] — The proposed defaults lack acceptance coverage on representative healthy suites
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The design acknowledges that the proposed defaults are unverified. Synthetic deadline tests and the documented override for a long aggregate runner do not establish that healthy large Xcode and Swift suites fit the enabled defaults.
- **Disposition Note**: Record the workload, host conditions, queue time, and measured headroom so later default changes can be checked against the same baseline.

### D11 [SHOULD_FIX] — External timeout settlement has no source for the promised output evidence digest
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: Local and external settlement share a durable result contract, but one result field exists only in the live supervisor's stream collector.
- **Disposition Note**: Explicitly specified outputEvidenceDigest provenance: local runner timeout settlement attaches its bounded collector digest, while external timeout recovery omits the optional outputEvidenceDigest key (never hashing empty output) while preserving runId, evidenceKind, timeoutStatus, timeout, and preExecUsageRejected=false.

## Implementation checks

- [ ] D10 [SHOULD_FIX] {"entrypoint":"plugins/t3-workflow/scripts/t3-test-gate.py run","expected":"The suites retain their normal exit and evidence semantics without a watchdog intervention. Observed wall time and the longest unprotected quiet interval are recorded against the respective limits.","invariant":"Healthy representative large suites finish under the shipped defaults.","scenario":"Run representative healthy Xcode and Swift suites without timeout overrides, including an Xcode run with a measurable guard wait and cold startup."}
