# Implementation Plan: Test-Gate Run Timeouts (Issue #72)

- **Trellis Task**: `01-01-test-gate-run-timeouts` (`.trellis/tasks/01-01-test-gate-run-timeouts`)
- **GitHub Issue**: [#72](https://github.com/kenxcomp/yoyo/issues/72) (bidirectionally linked in Stage 1; include `Closes #72` in PR description)
- **Workflow Tier**: `tdd` (Red/Blue contract-first, high-risk)
- **Locked Plan Docs**: `prd.md`, `design.md`

## 1. Ordered Verifiable Execution Steps

### Step 1 — Freeze Contract, Schemas & Validators (Host / Contract Commit)
1. Update `plugins/t3-workflow/references/test-policy.schema.json`, `plugins/t3-workflow/references/workflow-state.schema.json`, and `plugins/t3-workflow/scripts/t3-workflow-state.sh` together:
   - Add `quietTimeoutSeconds` and `wallTimeoutSeconds` (`integer`, `0..86400`) to `test-policy.schema.json`.
   - Add `$req_safe_nonneg_int` / `$req_safe_pos_int` (`0..9007199254740991`, `MAX_SAFE_INT = 2**53 - 1`) in `t3-workflow-state.sh` matching `maximum: 9007199254740991` in `workflow-state.schema.json`.
   - Add optional closed schemas for `activeRun.watch`, `activeRun.watch.termination`, `pendingFailureDiagnosis.timeoutStatus`/`timeout`, `failureHistory[*].timeoutStatus`/`timeout`, and `testGate.timedOutRuns[]` (`maxItems: 20`).
   - Update `check-reset` in `t3-workflow-state.sh` to refuse non-forced `reset --confirm` when `testGate.activeRun` is non-null (directing operators to `abort-run --kill`), while keeping `--force` override with archive preserved.
2. Freeze public signatures/constants in `plugins/t3-workflow/policy/run_watch.py` (stub/contract), `plugins/t3-workflow/policy/test_gate.py` (`DEFAULT_POLICY`, `validate_policy`, `_merge_policy`), `plugins/t3-workflow/policy/stale_run.py` (`recover_marked_timeout` / `allow_signal`), and `plugins/t3-workflow/scripts/t3-test-gate.py` CLI flags (`--quiet-timeout`, `--wall-timeout`).
3. Verify schema/Perl key parity (`test_stale_run_unit.py`, `test_heavy_build_unit.py`, `test-t3-workflow-state.sh`).

### Step 2 — Red Business Integration Tests (Parallel Red Worktree)
Author failing end-to-end integration tests in `plugins/t3-workflow/tests/test_run_timeouts.py` exercising the real `plugins/t3-workflow/scripts/t3-test-gate.py run`, `status`, `abort-run`, `record-failure-cause`, and `t3-workflow-state.sh reset` entrypoints across `AC2`–`AC5` (see Acceptance Mapping below).

### Step 3 — Blue Production Implementation & Unit Tests (Parallel Blue Worktree)
1. Implement `plugins/t3-workflow/policy/run_watch.py` (`<= 500` lines):
   - Timeout config resolution & strict validation (`CLI > env > user-project > repo > user-default > default`, `0..86400`, source categories).
   - Deterministic monotonic `RunWatch` state machine (`running` vs `lock-wait`, 150 s freshness window independent of quiet limit, `progressAfterLastLockWait`, inferred `lockWaitProtectedMs`, `MAX_SAFE_INT` saturation, out-of-range optional parsed `waited=`/`pid=` omission, bounded partial-line stderr guard matcher).
   - Invocation-wide raw-FD `BoundedFdWriter` (`daemon=True`, `1 MiB` / 256-chunk queue, plain whole-chunk `os.write`, `min(0.25, quiet_limit / 4)` full-queue wait, `5.0 s` live-drain / `0.5 s` stall-abandon / `1.0 s` final-notice envelope, complete overflow + shutdown-abandoned `droppedBytes` accounting, in-memory fallback for non-FD streams).
   - Bounded, secret-redacted `[T3_TEST_GATE_TIMEOUT]` JSON diagnostic formatter & conditional queue guidance.
2. Update `plugins/t3-workflow/policy/process_identity.py`:
   - Add bounded, group-filtered process-tree snapshot helper (`<= 64` rows: PID, PPID, PGID, elapsed, CPU, state, executable name only — no argv).
3. Update `plugins/t3-workflow/policy/stale_run.py`:
   - Extract shared bounded `SIGTERM` (2 s) -> `SIGKILL` (1 s) escalation helper.
   - Update `Gate.observe` to fall back to `activeRun.watch.termination.members` when `activeRun.cancel` is absent.
   - Enforce strict mutual exclusion inside `_write_intent` and `_clear` CAS callbacks (`return None` if `_has_termination_marker(run)`).
   - Implement `recover_marked_timeout` / `cancel_run(..., allow_signal=True)` handling `PROVEN_GONE` / `UNKNOWN + group_ended=True` (with brief live-runner grace when `phase == "terminating"`), omitting optional `outputEvidenceDigest` on external recovery, and routing `pause_fence._finish`, `end_older_run`, and `_abort`.
4. Update `plugins/t3-workflow/policy/invocation_error.py`:
   - Add deadline-aware non-reaping wait (`waitid(WNOHANG | WNOWAIT)` / macOS `kqueue` timeout) and deadline-bounded launcher orders/exec-status handshake.
   - Forward `SIGHUP` alongside `SIGTERM`/`SIGINT` via `_Launch.forward` when `SIGHUP` is not inherited as `SIG_IGN`.
   - Integrate decoupled pipe reading -> `_StreamCollector` + `RunWatch` -> `BoundedFdWriter` without breaking existing `run_managed_with_tee` callers when watch is omitted.
5. Update `plugins/t3-workflow/policy/test_gate.py`:
   - Extend `DEFAULT_POLICY`, `validate_policy`, `_merge_policy`, and policy loader diagnostics/sources.
   - Store initial `activeRun.watch` at claim; add bounded advisory watch updater; add pre-signal `watch.termination` marker writer (refusing if `activeRun.cancel` set).
   - Update `settle_active_run` for explicit timeout settlement (final-gate `pendingFailureDiagnosis` + `timedOutRuns`, planning `timedOutRuns` only, `cancelledRuns` precedence, `marker_committed`-gated claim-gone exit-124 handling vs exit-42 `RunGoneError`).
   - Copy `timeoutStatus` and `timeout` in `record_failure_cause`.
   - Update `_abort` to check `_has_termination_marker(ar)` before `OWNED_LIVE`/`UNKNOWN` guards and use closure `saw_marker` returning `None` (zero CAS save) inside `_abort._finish`.
6. Update `plugins/t3-workflow/scripts/t3-test-gate.py`:
   - Add `--quiet-timeout` and `--wall-timeout` flags on `run`.
   - Activate `BoundedFdWriter` at `cmd_run` entry before `claim_active_run` and `_record_builds` (flushing `sys.stdout`/`sys.stderr` once at entry).
   - Wire managed and monitored unmanaged paths (preserving unmanaged `0/0` inherited-terminal path), exit `124` on timeout, conditional guidance footers, and `"timedOutRuns"` in `cmd_status`.
7. Update `plugins/t3-workflow/scripts/install-skills.sh` (add `policy/run_watch.py`) and `plugins/t3-workflow/references/test-scope.md`.
8. Author focused Blue unit tests in `plugins/t3-workflow/tests/test_run_watchdog_unit.py` and extend parity tests in `plugins/t3-workflow/tests/test_stale_run_unit.py` and `plugins/t3-workflow/tests/test_heavy_build_unit.py`.

### Step 4 — Red-to-Green Verification, Regression & Packaging
1. Verify Red-only failure on pre-implementation tree, merge Blue, verify all Red & Blue tests pass.
2. Execute full regression suites:
   - `python3 -B -m unittest discover -s plugins/t3-workflow/tests`
   - `bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh`
   - `bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh`
   - Isolated installer check: `bash plugins/t3-workflow/scripts/install-skills.sh --target <tmp>` + `--check` + `--uninstall`.
3. Execute `D10` healthy-suite acceptance check on representative Xcode/Swift suites with shipped defaults and record measured wall/quiet headroom.

## 2. Acceptance Mapping (PRD AC1–AC6 & Legacy Coverage)

| Acceptance Criterion | Red Integration Tests (`test_run_timeouts.py`) | Blue Unit Tests (`test_run_watchdog_unit.py`, `test_stale_run_unit.py`, `test_heavy_build_unit.py`) | Legacy / Regression Coverage |
| --- | --- | --- | --- |
| **AC1** Bidirectional Issue #72 <-> Trellis link | Verified in Stage 1 (`task.json`, `prd.md`, GitHub Issue #72); PR includes `Closes #72` | N/A | N/A |
| **AC2** Quiet/wall timeouts & `CLI > env > policy > default` precedence | Silent child -> `stalled` + exit `124`; noisy infinite child -> `timed_out` + exit `124`; `0` disable; invalid values rejected before claim/launch; base-pinned vs dirty repo policy; ungoverned worktree policy; child natural exit `124` stays ordinary failure; unmanaged `0/0` inherited terminal | Config precedence matrix, validation errors, fake-clock tie (`wall` wins), launcher handshake timeout, `MAX_SAFE_INT` (`9007199254740991`) and `+1` boundary parity (`D5`), oversized 17-digit `waited=` omission | `test_policy.py`, `test_heavy_build_unit.py`, `test_test_gate.py` |
| **AC3** Lock-wait heartbeat exclusion, STALLED warnings, lossless/backpressured I/O, live `activeRun.watch` | 60 s heartbeat spacing with shorter quiet limit + mixed stdout/stderr (`D2`); live sentinel holder survives STALLED warning; conditional queue guidance across pure wait, silent acquisition (`progressAfterLastLockWait=False/True`), and running expiry (`D9`); 8 MiB lossless burst to pipe & file; pre-filled stderr with build-registration warning; `quiet=1s` slow forwarding + shutdown backlog `droppedBytes` + competing writer with zero `SIGABRT` (`D3`); live `status` inspection | Guard line parser (split chunks, CRLF, nested passthrough, stdout ignored, warning-only never queues), `RunWatch` state transitions, bounded advisory CAS throttle & fingerprint stability | `test_test_gate.py`, `test-t3-workflow-state.sh` |
| **AC4** Clean group kill, `SIGHUP`, atomic CAS recovery, reset safety, diagnostics | Leader exits on `SIGTERM` with `SIGTERM`-ignoring grandchild; child exits `0` on `SIGTERM`; unrelated sibling untouched; `SIGHUP` forwarding & `nohup` (`SIG_IGN`) on unmanaged runs (`D8`); `pause_fence.finish_pause` against `watch.termination` (`terminating`/`incomplete`/leaderless-live/`PROVEN_GONE`); plain `abort-run` settle-only (`UNKNOWN+group_ended=True`, `_abort._finish` zero-save concurrent marker) (`D1`); state-lock contention pre-marker & post-marker (`persistenceError`); external recovery omitting `outputEvidenceDigest` (`D11`); `marker_committed==True` vs cancel-before-marker claim-gone (`124` vs `42`) (`D4`); `reset --confirm` refusal & `--force` (`D6`); redacted `[T3_TEST_GATE_TIMEOUT]` + process tree | `process_identity` group snapshot & member-witness continuation, `stale_run._write_intent` / `_clear` mutual exclusion, `recover_marked_timeout(allow_signal=...)` unit matrix, redaction/truncation formatter | `test_stale_run.py`, `test_stale_run_unit.py`, `test_stale_run_flow.py`, `test_stale_run_review_unit.py`, `test_process_identity.py` |
| **AC5** Backward compatibility, `status`, provenance, CR gate | Normal passing/failing managed & unmanaged runs; drift checks; Stage 1 planning baseline; `record-failure-cause` rejects `invocation-error` for timeouts and copies `timeoutStatus`/`timeout` to `failureHistory`; `status` exposes `timedOutRuns` before and after diagnosis (`D7`); build vs verification separation; installed isolated CLI run | Legacy state round-trip without new optional keys, `status`/`check --json` key preservation | `test_test_gate.py`, `test_build_evidence.py`, `test_build_correction.py`, `test-t3-cr-state.sh` |
| **AC6** Full regression, D10 healthy suites, docs | D10 healthy Xcode/Swift suite measurement under shipped defaults | Schema/Perl 1-to-1 key parity | Full `t3-workflow` & `t3-cr-loop` suites + `install-skills.sh --check` |

## 3. Codified Invariants & Guard-Test Checklist

- [x] **I-1** Admission & ownership: managed runs modify only matching claim/lease; focused/ungoverned runs create no final-gate state.
- [x] **I-2** Signaling & isolation: `start_new_session=True`, verified `pgid` + `groupStart` + `members`, holder PID never signaled, `SIGHUP` forwarded unless `SIG_IGN` (`nohup` test).
- [x] **I-3** (`D1`, `D4`) Cancellation, recovery & settlement:
  - [x] D1 (`I-3`): Deterministic state-lock barrier tests covering both pre-signal emergency escalation and post-marker terminal commit failure, verifying durable marker recovery, lease handling, and exit 124.
  - [x] Plain `abort-run` settle-only tests (`UNKNOWN + group_ended=True` and concurrent marker in `_abort._finish` with zero revision bump and zero abort-originated signals) + `pause_fence.finish_pause` across all `watch.termination` states.
  - [x] D4 (`I-3`): Tests covering cancel-before-marker followed by reset and 20-row cancelledRuns eviction asserting exit 42 with zero successor mutation, alongside marker_committed==True external recovery variants returning exit 124.
- [x] **I-4** (`D9`, `D11`) Verification & calibrated guidance:
  - [x] D9 (`I-4`): Matching fake-clock tests for continued queueing vs silent slot acquisition with no subsequent output asserting identical conditional guidance and inferred lockWaitProtectedMs labeling.
  - [x] External recovery test after interrupting runner before settlement asserting optional `outputEvidenceDigest` is omitted (not empty-string hash) in `pendingFailureDiagnosis` and `failureHistory` while `invocation-error` diagnosis stays rejected.
- [x] **I-5** (`D2`, `D3`, `D5`) Observation, safe-integer parity & lossless-while-live raw-FD I/O:
  - [x] D2 (`I-5`): Fake-clock and CLI tests with 60-second heartbeat spacing, interleaved ordinary stdout/stderr output, and a shorter quiet limit confirming quiet protection survives and wall deadline stays unconditional.
  - [x] D3 (`I-5`): Tests with quiet_limit=1s under slow forwarding capacity release and shutdown backlog exceeding the 5s drain cap asserting zero false quiet expiry, exact exit status, and complete droppedBytes reporting.
  - [x] Additional D3 tests: 8 MiB lossless burst to pipe and regular file, pre-filled stderr with build-registration warning, and competing-writer stalls asserting exact exit status and zero `_enter_buffered_busy` `SIGABRT`.
  - [x] D5 (`I-5`): Schema and Perl validator boundary tests at MAX_SAFE_INT and MAX_SAFE_INT + 1 plus oversized 17-digit waited= heartbeat parsing verifying heartbeat recognition, quiet protection, and valid state persistence.
- [x] **I-6** (`D6`) Completion & reset safety: `t3-workflow-state.sh reset --confirm` refuses non-null `testGate.activeRun` under state lock and directs to `abort-run --kill`; `--force` overrides and preserves archive.

## 4. Reviewed Implementation Checks (Verbatim from Review Ledger)

- [x] D10 [SHOULD_FIX] {"entrypoint":"plugins/t3-workflow/scripts/t3-test-gate.py run","expected":"The suites retain their normal exit and evidence semantics without a watchdog intervention. Observed wall time and the longest unprotected quiet interval are recorded against the respective limits.","invariant":"Healthy representative large suites finish under the shipped defaults.","scenario":"Run representative healthy Xcode and Swift suites without timeout overrides, including an Xcode run with a measurable guard wait and cold startup."}

### D10 Measured Headroom (Shipped Defaults: 600 s quiet / 1800 s wall, zero overrides)

| Workload (`t3-test-gate.py run -- ...`) | Exit | Total Wall (vs 1800 s) | Guard Queue Time | Longest Unprotected Quiet (vs 600 s) | Watchdog Intervention |
| --- | ---: | ---: | ---: | ---: | --- |
| Ephemeral cold `swift test` (macOS arm64, idle) | 0 | 4.56 s | 0.00 s | 1.37 s | None |
| Ephemeral cold `swift test` (macOS arm64, concurrent host load) | 0 | 5.01 s | 0.00 s | 1.48 s | None |
| Ephemeral cold `xcodebuild test -destination platform=macOS` via real `~/.local/bin/xcodebuild` | 0 | 4.04 s | 0.00 s | 0.69 s | None |
| Guard-heartbeat integration tests (`test_run_timeouts.py` + `test_run_watchdog_unit.py`, 60 s heartbeat cadence, shorter quiet limits) | 0 | <= 127 s suite | Simulated 60 s cadence | Protected by 150 s freshness window | None |
| `yoyo` workflow regression suites (`test_run_timeouts.py`, `test-t3-workflow-state.sh`, `test-t3-cr-state.sh`) | 0 | 45 s – 1020 s | N/A | < 60 s | None |

> Scope note: `yoyo` is a Python/Shell plugin repository with no native Xcode application suite, and external repositories (`bookenp`, `kenotex`) are explicitly out of scope per Non-Goals. Live host observation during verification also confirmed that serialized single-slot machine-wide queues across external repos can exceed 30 minutes under heavy concurrent builds, reinforcing the `references/test-scope.md` guidance to override `--wall-timeout` when serialized multi-suite queues legitimately exceed 1800 s.
