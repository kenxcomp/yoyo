# Frozen TDD Contract: Test-Gate Run Timeouts (Issue #72)

Authoritative sources:
- `.trellis/tasks/01-01-test-gate-run-timeouts/prd.md`
- `.trellis/tasks/01-01-test-gate-run-timeouts/design.md`
- `.trellis/tasks/01-01-test-gate-run-timeouts/implement.md`

## 1. CLI, Environment, and Policy Contract

| Dimension | CLI Flag (on `t3-test-gate.py run`) | Environment Variable | Policy Key (`.t3-test-policy.json` / `~/.config/t3-workflow/test-policy.json`) | Default | Range |
| --- | --- | --- | --- | ---: | --- |
| Quiet / stall | `--quiet-timeout` | `T3_TEST_GATE_QUIET_TIMEOUT` | `quietTimeoutSeconds` | `600` | `0..86400` (`0` = disabled) |
| Hard wall-clock | `--wall-timeout` | `T3_TEST_GATE_WALL_TIMEOUT` | `wallTimeoutSeconds` | `1800` | `0..86400` (`0` = disabled) |

- **Precedence per dimension**: explicit CLI > environment > user `projects.<key>` > repository `.t3-test-policy.json` (git-pinned at `expectedBaseSha` when governed, working-tree when ungoverned) > user `default` > built-in default.
- **Validation**: unsigned ASCII decimal for CLI/env; exact JSON `int` (`type(v) is int`, rejecting booleans/floats/strings) for policy. Reject empty/malformed/signed/fractional/out-of-range values with an actionable source-and-key error BEFORE claim, build registration, or child launch. Validate applicable policy timeout fields even when another layer wins.
- **Source category enum**: `"cli" | "env" | "user-project" | "repository" | "user-default" | "default"`.
- **Suite identity**: `--quiet-timeout` and `--wall-timeout` appear before `--` / command remainder and MUST NOT alter `suiteKey` or `commandHash`.
- **Exit codes**:
  - Timeout (`stalled` or `timed_out`): `124`.
  - Earlier external cancellation (`activeRun.cancel` / `cancelledRuns`) or gate block / unmarked cleared claim: `42` (`BLOCK_EXIT_CODE`).
  - Normal child completion (including a child that naturally returns `124` without watchdog trigger): exact child exit code.
  - Unmanaged spawn failure: `127`.

## 2. Guard Heartbeat, Activity & Deadline Contract

- **Anchored stderr guard phrases** (stderr line boundaries only, bounded partial-line state across chunks & CRLF):
  - Lock-wait heartbeat: `[xcodebuild-guard] waiting for build slot` (optional `waited=<N>s`; omit `lockWaitedSeconds` if `<N>` outside `0..9007199254740991`, without breaking heartbeat recognition).
  - Lock-holder stall warning: `[xcodebuild-guard] WARNING: lock holder pid=<pid> appears STALLED` (optional `lastHolderStalledPid` only if `1 <= pid <= 9007199254740991`; preserves line in live stderr; never starts or refreshes `lock-wait`; holder PID is NEVER signaled).
  - Nested passthrough (`[xcodebuild-guard] nested xcodebuild detected...`) and guard-looking stdout are ordinary output.
- **Activity rules**:
  - Freshness window: `lock_wait_until = now + 150.0` (independent of `quietTimeoutSeconds`).
  - Ordinary stdout/stderr bytes update `lastOutputAt` / `lastProgressAt` (`last_progress_mono = now`) and set `progressAfterLastLockWait = True` if a lock-wait heartbeat was previously seen, **WITHOUT clearing active `lock_wait_until`**.
  - On freshness expiry (`now >= lock_wait_until`): transition `activity` to `"running"`, close `lockWaitProtectedMs` interval at `lock_wait_until`, set quiet expiry to `max(last_progress_mono, lock_wait_until) + quietTimeoutSeconds`.
  - Wall timeout counts total elapsed execution time unconditionally (`wall` wins a tie with `quiet`).

## 3. Closed-Schema State & Parity Contract (`MAX_SAFE_INT = 9007199254740991`)

Both `references/workflow-state.schema.json` and `scripts/t3-workflow-state.sh` enforce exact 1-to-1 closed key parity (`additionalProperties: false`) and integer range `0..9007199254740991` (`1..9007199254740991` for PIDs):

- `testGate.activeRun.watch` (optional on `activeRun`):
  - Required: `quietTimeoutSeconds`, `wallTimeoutSeconds`, `quietSource`, `wallSource`, `activity` (`"running"|"lock-wait"`), `lockWaitProtectedMs`, `progressAfterLastLockWait` (bool).
  - Optional: `executionStartedAt`, `lastOutputAt`, `lastProgressAt`, `lastLockWaitAt`, `lockWaitExpiresAt`, `lockWaitedSeconds`, `lastHolderStalledAt`, `holderStalledCount`, `lastHolderStalledPid`, `termination`.
- `testGate.activeRun.watch.termination` (optional on `watch`):
  - Required: `status` (`"stalled"|"timed_out"`), `triggeredAt`, `elapsedMs`, `quietMs`, `lockWaitProtectedMs`, `activityAtTrigger` (`"running"|"lock-wait"`), `progressAfterLastLockWait`, `phase` (`"terminating"|"incomplete"`), `evidenceKind` (`"build"|"verification"`), `planningBaseline` (bool), `members` (array `<= 64` of `{pid, start}`).
- `pendingFailureDiagnosis` & `failureHistory[*]` optional additions:
  - `timeoutStatus` (`"stalled"|"timed_out"`)
  - `timeout`: required `{quietTimeoutSeconds, wallTimeoutSeconds, quietSource, wallSource, triggeredAt, elapsedMs, quietMs, lockWaitProtectedMs, activityAtTrigger, progressAfterLastLockWait, groupOutcome ("terminated"|"killed"|"ended")}`, optional `{lastLockWaitAt, lockWaitedSeconds, lastHolderStalledAt, holderStalledCount, lastHolderStalledPid}`.
  - `record_failure_cause` copies both `timeoutStatus` and `timeout` into `failureHistory`.
  - Timeout failures always record `preExecUsageRejected: false` and `spawnFailureKind: null` (rejecting `invocation-error` diagnosis). Local settlement attaches bounded `outputEvidenceDigest`; external recovery omits optional `outputEvidenceDigest`.
- `testGate.timedOutRuns[]` (optional on `testGate`, `maxItems: 20`, unique by `runId`):
  - Required: `runId`, `headSha`, `treeHash`, `commandSummary`, `timeoutStatus`, `activityAtTrigger`, `progressAfterLastLockWait`, `elapsedMs`, `quietMs`, `lockWaitProtectedMs`, `groupOutcome`, `planningBaseline`, `triggeredAt`, `endedAt`.
  - Optional: `lastHolderStalledPid`, `holderStalledCount`.
- `t3-test-gate.py status`: preserves all existing keys and adds `"timedOutRuns": tg.get("timedOutRuns") or []`.
- `t3-workflow-state.sh reset --confirm` (`check-reset`): refuses non-forced reset when `testGate.activeRun` is non-null (directing to `abort-run --kill`); `--force` overrides while archiving state.

## 4. Process-Group Isolation, Lock-Free Bounded I/O & Recovery Contract

- Both managed and monitored unmanaged runs execute in `start_new_session=True` (`_Launch`), forwarding `SIGTERM`, `SIGINT`, and — unless inherited as `SIG_IGN` — `SIGHUP`. Unmanaged `0/0` keeps existing inherited-terminal execution.
- Invocation-wide raw-FD `BoundedFdWriter` (`daemon=True`, `1 MiB` / 256-chunk queue, plain whole-chunk `os.write`, no `select`/512B slicing, no Python `BufferedWriter` locks, no `O_NONBLOCK` mutation) activates at `cmd_run` entry BEFORE `claim_active_run` and `_record_builds`. Full-queue reader wait is capped at `min(0.25, quiet_limit / 4)` (or `0.25 s` if quiet disabled). Shutdown live-drain cap `5.0 s`, stall-abandon `0.5 s`, final stderr notice drain `<= 1.0 s`; both overflow and shutdown-abandoned bytes are counted in `droppedBytes`.
- Mutual exclusion inside every CAS write callback (`stale_run._write_intent`, `stale_run._clear`, `test_gate._abort._finish`, pre-signal marker commit). `Gate.observe` uses `watch.termination.members` when `cancel` is absent. `stale_run.recover_marked_timeout` / `cancel_run(..., allow_signal=...)` routes `pause_fence._finish`, `end_older_run`, and `_abort` (`allow_signal=False` settle-only for plain `abort-run`, accepting `UNKNOWN + group_ended=True` with zero signals and zero CAS save on concurrent marker detection).
- Local claim-gone exit-`124` fallback applies ONLY when `marker_committed == True` or readable state positively matches `runId` in `timedOutRuns`/`pendingFailureDiagnosis`/`failureHistory`; otherwise missing unmarked claim preserves `RunGoneError` -> exit `42`.
- Diagnostic output on stderr: single bounded JSON line prefixed `[T3_TEST_GATE_TIMEOUT] ` containing `status`, `activityAtTrigger`, `progressAfterLastLockWait`, `elapsedMs`, `quietMs`, `lockWaitProtectedMs`, `quietTimeoutSeconds`, `wallTimeoutSeconds`, `quietSource`, `wallSource`, guard fields, signal attempts, `groupOutcome`, `stateConfirmation`, optional `persistenceError`, optional `droppedBytes`, optional recovery command, `processes` (`<= 64` group-filtered rows with PID, PPID, PGID, elapsed, cpu, state, comm — no argv), and redacted bounded `stdoutTail` / `stderrTail` (`<= 2048` bytes each).
- Queue guidance for managed final-gate timeouts is strictly conditional whenever `activityAtTrigger == "lock-wait"` (never definitive proof of unacquired slot); running timeouts stay neutral and report prior `lockWaitProtectedMs` as context only.
