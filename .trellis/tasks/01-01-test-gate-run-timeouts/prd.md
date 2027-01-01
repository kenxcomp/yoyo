# Add Quiet-Watch and Wall-Clock Timeouts to `t3-test-gate.py run` (Issue #72)

- **Trellis Task ID**: `01-01-test-gate-run-timeouts`
- **Trellis Task Path**: `.trellis/tasks/01-01-test-gate-run-timeouts`
- **GitHub Issue**: [#72](https://github.com/kenxcomp/yoyo/issues/72) (`https://github.com/kenxcomp/yoyo/issues/72`)
- **Related Bookenp Incident Issue**: [kenxcomp/kenledger#54](https://github.com/kenxcomp/kenledger/issues/54)
- **Cross-Repo Handoff**: `xh-598af44bbc3c1121be1549223d23a853`
- **Priority / Risk Tier**: P1 / High-Risk (TDD, strict design review)
- **PR Requirement**: Include `Closes #72` in the PR description.

## 1. Background & User Scenario

Triggered by the 2027-01-01 ~100-minute `xcodebuild-guard` / CoreSimulator `DTServiceHub` stall incident across Bookenp (`kenxcomp/kenledger#54`) and Kenotex: when `xcodebuild test` stalled at 0% CPU before XCTest launched, Apple's `-test-timeouts-enabled YES` never fired, and `plugins/t3-workflow/scripts/t3-test-gate.py run` had neither a quiet/stall watchdog nor a hard wall-clock timeout. As a result, the hung child held the machine-wide `xcodebuild-guard` compile lock indefinitely and kept `testGate.activeRun` stuck in a running state.

P1 (GitHub Issue #72) adds configurable quiet/stall watchdog and hard wall-clock timeouts to `plugins/t3-workflow/scripts/t3-test-gate.py run`, explicitly excluding legitimate `xcodebuild-guard` lock-wait heartbeats from false stall kills, with clean process-group termination (`SIGTERM` -> grace -> `SIGKILL`), clean `testGate.activeRun` / run state finalization, and actionable tail-log and child process-tree diagnostics.

## 2. Locked Decisions (Verbatim)

1. **USER-MANDATED TRACKING WORKFLOW (must complete BEFORE any production implementation begins)**: GitHub Issue #72 (`https://github.com/kenxcomp/yoyo/issues/72`) has already been created in `kenxcomp/yoyo`. In Stage 1, BEFORE implementation starts, create the corresponding Trellis task card under `.trellis/tasks/` in `yoyo`, record GitHub Issue #72 and its URL inside the Trellis task card (`prd.md` / `task.json`), and update GitHub Issue #72 (via `gh issue edit` or comment) with the Trellis task ID and path so the bidirectional link is established before Stage 2 coding starts. Include `Closes #72` in the PR description.
2. **Configurable quiet/stall and hard wall-clock timeouts**: support CLI flags, environment variables, and `.t3-test-policy.json` / `~/.config/t3-workflow/test-policy.json` policy overrides with backward-compatible defaults safe for large Xcode/Swift test suites (e.g., quiet/stall timeout ~600s and hard wall-clock timeout ~1800s or tuned cleanly to yoyo policy conventions, plus ability to override or disable cleanly per policy/flag).
3. **Lock-wait heartbeat exclusion contract**: `~/.local/bin/xcodebuild` emits periodic stderr lines prefixed with `[xcodebuild-guard] waiting for build slot` every 60s and `[xcodebuild-guard] WARNING: lock holder pid=... appears STALLED` when a lock holder is idle at 0% CPU for >=300s. P1 MUST treat active lock-wait heartbeats as queued lock-wait (NOT stalled test execution, so legitimate queue waiting is NEVER falsely killed by the quiet/stall timer), while clearly surfacing lock-holder STALLED warnings and persisting structured heartbeat/timeout metadata in `testGate.activeRun` so P2 (Issue #73, watchdog orphan/stalled detection) can directly reuse it.
4. **Clean termination, state cleanup & diagnostics**: on quiet/stall or wall-clock timeout, cleanly terminate the child process group (`SIGTERM` -> grace -> `SIGKILL`, reusing/aligning with `policy/stale_run.py` and `policy/process_identity.py`), finalize `testGate.activeRun` (and release/close run state cleanly with clear `timed_out`/`stalled` status — never leaving stale running locks), and emit tail stdout/stderr logs plus child process-tree diagnostics.
5. **Backward compatibility & invariants**: preserve existing `t3-test-gate.py run` JSON fields, exit semantics for passing and normal failing runs, provenance, final-gate verification, and single-writer invariants.

## 3. Non-Goals (Verbatim)

- Do not implement P2 (Issue #73, group watchdog orphan detection — handled in a separate follow-up PR after P1 lands).
- Do not modify `bookenp` (`kenxcomp/kenledger`), `kenotex`, or `~/.local/bin/xcodebuild`.
- Do not kill processes owned by other repositories or bypass machine-wide `xcodebuild-guard` locks.
- Do not weaken existing `t3-test-gate.py run` provenance or final-gate verification.

## 4. Remaining Assumptions (Verbatim)

- Default thresholds (~600s quiet/stall, ~1800s hard wall-clock) may be fine-tuned in Stage 1 based on yoyo's policy conventions as long as they are safe for large Xcode/Swift suites and fully configurable.
- Target CR tier for Stage 3 is high-risk.

## 5. Verified Codebase Context & Integration Boundaries

### 5.1 Current `t3-test-gate.py run` Execution Paths
- **`plugins/t3-workflow/scripts/t3-test-gate.py`**:
  - `cmd_run` executes commands in two modes:
    1. **Managed final-gate run (`managed_final == True`)**: claims `testGate.activeRun` via `test_gate.claim_active_run(...)`, runs `invocation_error.run_managed_with_tee(...)` with `start_new_session=True`, attaches `pgid` + `groupStart` via `_is_attached` -> `test_gate.update_active_run_pgid(...)`, and finalizes via `test_gate.settle_active_run(...)`.
    2. **Unmanaged / focused run (`managed_final == False`)**: currently calls `subprocess.run(argv, ...)` or `subprocess.run([bash_bin, "-c", cmd_str], ...)` with no session isolation, no output streaming monitor, and no quiet/wall-clock timeout.
  - Both paths go through `t3-test-gate.py run`; quiet/stall and wall-clock timeouts should work consistently across `t3-test-gate.py run` invocations (with managed final-gate runs additionally updating and finalizing `testGate.activeRun` / `testGate` state cleanly).
- **`plugins/t3-workflow/policy/invocation_error.py`**:
  - `_Launch` starts a minimal built-in `_LAUNCHER` with `start_new_session=True`, pipes stdout/stderr, attaches `pgid` before `execve`, and streams unbuffered chunks via `_tee` + `_StreamCollector` (O(1) memory head/tail capture + line scanning).
  - Currently `_tee` calls `launch.wait()` blocking indefinitely with no quiet-output watchdog, no wall-clock deadline, no heartbeat recognition, and no timeout termination path.
- **`plugins/t3-workflow/policy/process_identity.py` & `plugins/t3-workflow/policy/stale_run.py`**:
  - Provide verified start-identity (`runnerStart`, `groupStart`), process-group ownership proof (`observe`, `signal_group`, `child_group_identity`), `SIGTERM` -> grace (`TERM_SECONDS`) -> `SIGKILL` (`KILL_SECONDS`) escalation, and atomic `testGate` CAS mutations (`Gate`, `cancel_run`, `close_run`, `cancelledRuns`).
  - Note: external cancellation (`newer-state`, `decision-required`, `operator-abort`) can race concurrently with timeout termination; single-writer CAS ordering (`activeRun.cancel` vs settlement/finalization) MUST remain race-safe.
- **`plugins/t3-workflow/policy/test_gate.py`**:
  - Loads policy from `~/.config/t3-workflow/test-policy.json` (`default` and `projects.<key>`) and `.t3-test-policy.json` (git-pinned at `expectedBaseSha` when governed, working-tree file when ungoverned).
  - `validate_policy` enforces strict key allowlists (`additionalProperties: false` mirrored in `references/test-policy.schema.json`). Note: an older policy loader rejects unknown keys in a policy file (documented in `references/test-scope.md`).
  - `settle_active_run` clears `activeRun`, checks worktree drift, revokes/decrements lease, and records passing runs into `verifiedFullRuns`/`buildRuns` or failing runs into `pendingFailureDiagnosis` (unless planning baseline or externally cancelled).
- **`plugins/t3-workflow/scripts/t3-workflow-state.sh` & `plugins/t3-workflow/references/workflow-state.schema.json`**:
  - Strictly validates `testGate`, `testGate.activeRun`, `testGate.cancelledRuns`, `testGate.pendingFailureDiagnosis`, and `testGate.failureHistory` via Perl schema checks (unknown keys fail validation). Any new optional fields added to `activeRun`, `pendingFailureDiagnosis`, `failureHistory`, or `testGate` MUST be added consistently in `t3-workflow-state.sh`, `workflow-state.schema.json`, and `test_gate.py`, while preserving backward compatibility with existing states that omit them.
- **`plugins/t3-cr-loop/scripts/t3-cr-state.sh`**:
  - Reads `testGate.activeRun` and `testGate.pendingFailureDiagnosis` to verify final-gate readiness (`FINAL_GATE_OK=0` if `activeRun` is non-null or `pendingFailureDiagnosis` is non-null). Leaving a non-null `activeRun` blocks CR/delivery, so timeout finalization MUST clear `activeRun` cleanly once the child process group has terminated (and handle incomplete termination explicitly if a process refuses to die).

### 5.2 Exact `~/.local/bin/xcodebuild` Guard Output Contract (Verified Read-Only)
From `~/.local/bin/xcodebuild` (lines 410–447):
- Periodic lock-wait heartbeat emitted to stderr every 60s (unless `XCODEBUILD_GUARD_QUIET=1`):
  ```text
  [xcodebuild-guard] waiting for build slot (max=<slots>, waited=<N>s; held by: <holder_desc>)
  ```
- Non-destructive lock-holder stall warning emitted to stderr when the same lock holder has CPU delta < 0.5s over >=55s after >=`XCODEBUILD_GUARD_STALL_WARN_SECS` (default 300s):
  ```text
  [xcodebuild-guard] WARNING: lock holder pid=<pid> appears STALLED (CPU delta=<d>s over <dt>s, observed held>=<h>s; <holder_desc>). Not killing automatically; inspect simulator/DTServiceHub or abort the holder.
  ```
- Nested passthrough notice (not a lock wait):
  ```text
  [xcodebuild-guard] nested xcodebuild detected (outer pid=<pid>); passing through without re-locking
  ```

## 6. Functional & Non-Functional Requirements

### R1. Configurable Thresholds & Override Precedence
- Support two independent timeout dimensions on `t3-test-gate.py run`:
  1. **Quiet / Stall Timeout** (seconds without meaningful non-heartbeat output while actively executing): default safe for large Xcode/Swift suites (e.g., 600s); `0` (or explicit disable value) disables the quiet watchdog.
  2. **Hard Wall-Clock Timeout** (total elapsed wall-clock seconds, including or accounting cleanly for execution vs lock-wait — design must specify exact interaction with lock-wait clearly and safely): default safe for large Xcode/Swift suites (e.g., 1800s); `0` disables the wall-clock timeout.
- Configuration precedence (highest to lowest):
  1. Explicit CLI flags on `t3-test-gate.py run` (e.g., `--quiet-timeout`, `--wall-timeout` — exact names finalized in Design)
  2. Environment variables (e.g., `T3_TEST_GATE_QUIET_TIMEOUT`, `T3_TEST_GATE_WALL_TIMEOUT`)
  3. Policy file overrides via `.t3-test-policy.json` (pinned at `expectedBaseSha` when governed) and `~/.config/t3-workflow/test-policy.json` (`default` and `projects.<key>` layers following existing `load_policy` merge rules)
  4. Built-in backward-compatible defaults
- Validate inputs strictly (reject negative/non-integer/out-of-bounds values cleanly with actionable errors; allow `0` to disable cleanly).
- Governed-mode security invariant: design must explicitly evaluate whether CLI/env overrides may lengthen/disable timeouts during governed final-gate runs vs policy bounds, while ensuring CLI/env/policy override precedence works cleanly and predictably for legitimate callers and automated tests.

### R2. Lock-Wait Heartbeat Exclusion & STALLED Warning Surfacing
- Recognize stderr lines matching `[xcodebuild-guard] waiting for build slot` as **queued lock-wait heartbeats**:
  - While the child is actively emitting lock-wait heartbeats (queued waiting for a machine-wide build slot), the quiet/stall watchdog MUST NOT falsely classify the run as stalled or kill it.
  - Transition cleanly out of lock-wait state once real non-guard output arrives (or if lock-wait heartbeats cease beyond an appropriate threshold — design must explicitly specify how `lockWait` enters, refreshes, and exits, including the edge case where a waiting child itself freezes or finishes waiting and enters silent compilation/testing).
- Recognize stderr lines matching `[xcodebuild-guard] WARNING: lock holder pid=... appears STALLED`:
  - Surface these warnings clearly in diagnostics/metadata (and preserve them in live stderr output), without killing processes owned by other repositories or bypassing machine-wide locks.
- Persist structured heartbeat/timeout metadata in `testGate.activeRun` (throttled/bounded writes so `t3-workflow-state.json` CAS contention stays minimal and lock-free during normal high-output bursts) so P2 (Issue #73, group watchdog orphan/stalled detection) can directly consume:
  - Configured timeout thresholds (quiet & wall-clock) and/or deadlines
  - Last output timestamp / last activity state (`running` vs `lock-wait`)
  - Last lock-wait heartbeat timestamp / waited info / lock-holder STALLED warning indicator & count/timestamp

### R3. Clean Process-Group Termination (`SIGTERM` -> grace -> `SIGKILL`)
- Both managed final-gate runs and unmanaged `t3-test-gate.py run` invocations MUST run the child in its own process group/session (`start_new_session=True`) when timeout monitoring is active so the entire descendant tree can be terminated cleanly without harming the parent runner or sibling processes.
- On quiet/stall or hard wall-clock timeout:
  1. Verify process-group ownership (reusing/aligning with `policy/process_identity.py` and `policy/stale_run.py` for managed runs; safe non-reaped child pgid checks for unmanaged runs).
  2. Capture child process-tree diagnostics BEFORE/DURING termination so operators can see which descendant (e.g., `xcodebuild`, `simctl`, `DTServiceHub`, `xctest`) was stuck.
  3. Escalate `SIGTERM` -> bounded grace wait -> `SIGKILL` to the child process group until the group is confirmed gone (or report incomplete termination explicitly if unkillable processes remain).
  4. Never kill processes outside the run's verified process group; never kill another repo's lock holder.
  5. Race safety: if external cancellation (`activeRun.cancel` from `abort-run --kill`, `newer-state`, or `decision-required` pause) already won CAS before timeout finalization, honor cancellation semantics without corrupting `testGate`.

### R4. State Finalization & Failure Semantics
- On timeout/stall of a managed final-gate run:
  - Finalize `testGate.activeRun` cleanly (set `activeRun = None` once the process group is terminated; never leave a stale running lock behind).
  - Record clear `timed_out` / `stalled` termination metadata/status (in finalized run/failure state and diagnostics) so callers, `status`, and P2 can distinguish `stalled` (quiet timeout) vs `timed_out` (wall-clock timeout) from normal test failures and external cancellations.
  - Preserve final-gate invariants: a timed-out/stalled run MUST NEVER be recorded as a verified pass in `verifiedFullRuns` or `buildRuns`; it must revoke the active lease (like a failure) and follow clear diagnosis/recovery semantics (consistent with `pendingFailureDiagnosis` and `t3-cr-state.sh`).
  - Handle Stage 1 planning baseline runs appropriately (diagnostic only, never creating `pendingFailureDiagnosis`, cleanly clearing `activeRun`).
- Exit code: return a clear, deterministic non-zero exit code on timeout/stall (preserving existing exit codes for passing (`0`), blocked (`42`), and normal failing runs).

### R5. Actionable Diagnostics
- On quiet/stall or wall-clock timeout, emit a structured, human- and agent-actionable diagnostic summary to stderr containing:
  - Timeout reason (`stalled` vs `timed_out`), elapsed wall time, quiet duration, configured thresholds, and whether lock-wait heartbeats or lock-holder STALLED warnings were observed.
  - Signal escalation outcome (`SIGTERM` / `SIGKILL`, group confirmed terminated vs remaining).
  - Bounded, secret-redacted tail of stdout and stderr (reusing existing redaction in `invocation_error.py`).
  - Snapshot of the child process tree (PID, PPID, PGID, elapsed/CPU time, state, command) captured before kill.

### R6. Backward Compatibility, Documentation & Cross-Plugin Consistency
- Preserve existing `t3-test-gate.py run` behavior, JSON fields (`status`, `check --json`, `unlock-final`, `abort-run`, etc.), exit semantics for passing and normal failing runs, provenance (`outputEvidenceDigest`, `preExecUsageRejected`, `spawnFailureKind`), drift verification, final-gate verification, and single-writer CAS invariants.
- Keep `references/test-policy.schema.json`, `references/workflow-state.schema.json`, `scripts/t3-workflow-state.sh`, and `references/test-scope.md` strictly synchronized.

## 7. Behavior Coverage Matrix (New, Retained, Changed, Retired)

| Behavior | Category | Observable Input / Output | Owner | Test Coverage |
| --- | --- | --- | --- | --- |
| Quiet/stall watchdog triggers after threshold with no non-heartbeat output | New | Silent child under `t3-test-gate.py run` -> process group terminated (`SIGTERM` -> `SIGKILL`), `activeRun` cleared, status recorded as `stalled`, non-zero exit, tail logs + process tree printed | Red (integration) + Blue (unit) | New timeout unit & integration tests |
| Hard wall-clock timeout triggers even with continuous output | New | Noisy infinite child under `t3-test-gate.py run` -> process group terminated, `activeRun` cleared, status recorded as `timed_out`, non-zero exit, diagnostics printed | Red (integration) + Blue (unit) | New timeout unit & integration tests |
| CLI > Env > Policy (`projects` > repo `.t3-test-policy.json` > user `default`) > Built-in defaults precedence & `0` disable | New | Combinations of flags, env vars, policy files -> effective thresholds resolved & validated; invalid values rejected cleanly | Red (integration) + Blue (unit) | Policy validation & CLI precedence tests |
| `[xcodebuild-guard] waiting for build slot` stderr heartbeats excluded from quiet/stall kill | New | Child emitting `[xcodebuild-guard] waiting for build slot ...` periodically while silent otherwise -> survives past quiet threshold, `activeRun` records lock-wait heartbeat metadata | Red (integration) + Blue (unit) | Lock-wait heartbeat tests |
| `[xcodebuild-guard] WARNING: lock holder pid=... appears STALLED` surfaced clearly | New | Child emitting lock-holder STALLED warning on stderr -> warning preserved in output, recorded in `activeRun` metadata & diagnostics; other repo's lock holder never killed | Red (integration) + Blue (unit) | Lock-wait STALLED warning tests |
| Process-group termination (`SIGTERM` -> grace -> `SIGKILL`) including SIGTERM-ignoring grandchild | New | Child spawning grandchild that traps `SIGTERM` -> escalates to `SIGKILL`, entire process group gone, `activeRun` cleared | Red (integration) + Blue (unit) | Process-group escalation tests |
| Structured timeout/heartbeat metadata persisted on `testGate.activeRun` during live run | New | Inspect `t3-test-gate.py status` / `t3-workflow-state.json` while run is live -> `activeRun` includes heartbeat/timeout metadata validated by `t3-workflow-state.sh` | Red (integration) + Blue (unit) | State schema & live status tests |
| Concurrent cancellation race (`abort-run --kill` / `newer-state` / pause vs timeout) | Changed | External cancel intent committed while watchdog running -> respects cancellation CAS, no state corruption or stale `activeRun` | Blue (unit) + Red (integration) | Race/stale-run regression tests |
| Normal passing & failing managed/unmanaged `t3-test-gate.py run` callers | Retained | Existing passing, normal failing, drift, pre-exec invocation error, heavy build, planning baseline, `status`, `check --json`, `stale_run` suites | Existing + Red/Blue | Full existing `test_test_gate.py`, `test_stale_run*.py`, `test_policy.py`, `test-t3-workflow-state.sh`, `test-t3-cr-state.sh` |
| No obsolete UI tests | N/A | CLI/backend-only change; no UI components removed or redesigned | N/A | N/A |

## 8. Observable Acceptance Criteria

1. **Bidirectional Issue/Trellis Tracking**: `.trellis/tasks/01-01-test-gate-run-timeouts` exists with GitHub Issue #72 (`https://github.com/kenxcomp/yoyo/issues/72`) recorded in `prd.md` and `task.json`, and GitHub Issue #72 is updated with the Trellis task ID (`01-01-test-gate-run-timeouts`) and path (`.trellis/tasks/01-01-test-gate-run-timeouts`) before Stage 2 implementation begins.
2. **Quiet/Stall & Wall-Clock Timeouts + Precedence**: Automated unit and integration tests prove quiet/stall timeout, hard wall-clock timeout, disable (`0`), validation errors, and CLI > env > policy > default override precedence for `t3-test-gate.py run`.
3. **Lock-Wait Heartbeat Exclusion & STALLED Warning Surfacing**: Automated tests prove `[xcodebuild-guard] waiting for build slot` stderr heartbeats are treated as queued lock-wait and never trigger false stall kills, while `[xcodebuild-guard] WARNING: lock holder pid=... appears STALLED` lines are surfaced clearly and structured metadata is persisted in `testGate.activeRun`.
4. **Clean Termination, Finalization & Diagnostics**: Automated tests prove clean child process-group termination (`SIGTERM` -> grace -> `SIGKILL`), managed `testGate.activeRun` finalization with clear `timed_out` / `stalled` status (zero stale running locks left behind), and secret-redacted tail stdout/stderr + child process-tree diagnostic output.
5. **Backward Compatibility & Invariants**: Automated tests prove existing passing and normal failing `t3-test-gate.py run` callers preserve exit semantics, JSON fields, final-gate verification, drift checks, and provenance invariants.
6. **Full Suite & Docs**: Existing `yoyo` `t3-workflow` test suite (including `test_test_gate.py`, `test_stale_run*.py`, `test_process_identity.py`, `test_policy.py`, `test-t3-workflow-state.sh`, and `test-t3-cr-state.sh`) passes cleanly; `references/test-scope.md`, `references/test-policy.schema.json`, and `references/workflow-state.schema.json` are updated consistently.
