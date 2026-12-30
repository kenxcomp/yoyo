# Execution plan: Heavy-build deferral and stale-run cancellation

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-8, the tables and the acceptance table). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes these three sections through `--scope-brief`. Anything outside them is a separate task: no change to the WIP cap, to the CR severity rules or to lock scripts of other repositories. No UI changes.

These limits are part of the design and are not reopened in later reviews:

- (a) Processes that left the recorded process group are not ended. The gap between proof and signal is the POSIX minimum.
- (b) A command that ends by itself between the last observation and the intent is recorded as cancelled. This costs one repeated run.
- (c) A run without a recorded start identity is never signalled by another process. The user ends it, and `abort-run` clears the record.
- (d) Return to a plugin version from before the feature is not supported while a task state has the new keys.
- (e) A failure that an older version recorded is not satisfied or corrected by a build. A new HEAD resolves it.
- (f) If the claim file of an ungrouped pause report cannot be created, a repetition of the report after the disk has recovered can end a managed run of the same worktree that was started in between. The report itself is never prevented.

The design review was closed by a user decision after seven rounds (`dispose_and_close_review`). The last correction of D4, the claim file of an ungrouped report, has no independent review. Stage 3 must look at it first.

## Stop conditions

Stop and report `blocked-replan-required` through the result channel if:

- the calibration in step 1 shows that `exec` changes the start identity, that `proc_pidinfo` cannot read an own process on a supported macOS version, or that the launcher changes the exit status or the group behavior of `timeout`;
- a mandatory guard below cannot be made green as the design describes. Do not weaken the test;
- a change to the wake, the canonical event, the digest or the stdout of a report, to a frozen message schema, to the lock order, or to an input document of the replay benchmark (`references/{incident,delivery,communication,coordinator-templates}.md`) becomes necessary.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/stale_run_support.py`, `tests/fixtures/build_obligations/`, `tests/test_heavy_build.py`, `tests/test_build_evidence.py`, `tests/test_process_identity.py`, `tests/test_stale_run.py`, `tests/test_stale_run_flow.py`, the new fixture block in `plugins/t3-cr-loop/scripts/test-t3-cr-state.sh` | Business tests through the real hook, CLI, flow and state helper, with real processes and temporary Git repositories under a temporary `HOME` |
| Blue | New `policy/{heavy_build,build_evidence,process_identity,stale_run}.py`; wiring in `policy/{test_gate,invocation_error}.py`, `scripts/{t3-test-gate,t3-flow}.py`, `communication/{continuation,delivery,reconcile,group_cli,evidence}.py`; `scripts/t3-workflow-state.sh`, `plugins/t3-cr-loop/scripts/t3-cr-state.sh`; `references/{test-policy,workflow-state}.schema.json`; `scripts/install-skills.sh`; `tests/test_{heavy_build,stale_run}_unit.py`, `tests/test_install.py`, isolation classes in `tests/test_observation_isolation.py`; documents of step 8 | Implementation, unit tests, documentation |

The lists do not overlap. Each new production module has at most 500 lines. `test_gate.py` gets calls and data passing only. All other existing tests stay frozen, and no existing assertion changes. The isolation classes of the Red files are added by Blue when Red is merged. Tests inject the clock, the process snapshot and the signal function through parameters that the contract fixes. No environment variable, flag or bypass is added to production code for tests.

## Steps

The commits of steps 4, 6 and 7 can be withdrawn separately. No trigger is wired before step 5 is green on macOS and Linux.

1. **Calibrate.** With sample processes, check on macOS and Linux: PID, PGID, session and start identity before and after `exec`; the reading of own processes; the behavior of a `timeout`-wrapped command; restored signal dispositions; the closed second pipe on success. Check the accepted spellings of Xcode actions and flags against `xcodebuild -help` if Xcode is present. Record the results without private paths.
2. **Freeze the contract.** Fix module interfaces, injected parameters, option names (`--allow-superseded-run`), block codes, message texts that tests read, the state keys of the design table, the time limits and test IDs in the TDD contract. Record the baseline of the affected suites. Red writes the tests. Behavior that is kept is recorded as preserved, never as Red.
3. **State keys and schemas.** The closed validator in `t3-workflow-state.sh`, both schemas and the installer list. Old states and policies load unchanged.
4. **Heavy classification.** `heavy_build.py`, policy keys, the one internal decision for hook, `check`, `run`, unlock, failure capture and correction, and the block messages.
5. **Build evidence, then the process layer.** These are two independent slices.
   - Slice A: `build_evidence.py`, both obligation resolvers on the shared fixtures, corrections, deduplication, status and projection. It needs step 4.
   - Slice B: `process_identity.py`, the launcher in `invocation_error.py`, observation, intent, escalation, close, lease rule, deadline and `abort-run`. It needs step 3 only.
6. **Newer state.** The shared two-phase admission of `unlock_final`, `grant_override` and `claim_active_run`, and `--allow-superseded-run` in `t3-cr-state.sh` with its two callers.
7. **Pause.** The slot helpers in `continuation.py`, the claim file of ungrouped reports, prepare, report and finish in `t3-flow.py`, and the calls of `finish_pause` in consume, reconcile, resume-convergence and admission. All of them run outside flow locks.
8. **Documentation.** `references/test-scope.md` (new keys, messages, limits (a) to (f), upgrade order), `references/{stage2,stage3}.md`, step 8 of `plugins/t3-cr-loop/references/review-protocol.md`, the affected skill text, and `README.md` and `README_CN.md` of both plugins.
9. **Integrate.** Merge Red first, confirm Red for each ID, merge Blue, confirm Green for each ID.
10. **Verify** on the final commit, as listed below.

## Test and acceptance mapping

The complete case list of each row is in the acceptance table of `design.md`. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC-1 / CE-1 | `test_heavy_build.py`: hook, `check` and `run` with a stub executable; `test_build_evidence.py` and `test-t3-cr-state.sh`: the shared obligation fixtures | Argument table, wrapper forms |
| AC-2 / CE-1 | `test_heavy_build.py`: commands that stay free, recorded as preserved | Configuration names as a table |
| AC-3 / CE-1 | `test_heavy_build.py`: pinned project and user files, bad values, legacy files | Loader and merge order |
| AC-4 / CE-2 | `test_stale_run_flow.py`: the slot table, crash points, replays and concurrent reports | Slot helpers |
| AC-5 / CE-2 | `test_stale_run_flow.py`: commit, unlock and run without manual steps, Stage 3 paths | Lease rule as a table |
| AC-6 / CE-2 | `test_stale_run.py`: a group that resists TERM, the `timeout` wrapper, a held state lock | Deadline arithmetic with an injected clock |
| AC-7 / CE-2 | `test_process_identity.py`: no signal for each failed proof, the foreign process survives | Parsers of the platform adapters |
| AC-8 | `test_stale_run.py`: fixed interleavings at claim, attach, intent, settlement and close | Close function, both callers in each order |
| AC-9 / CE-3 | `test_stale_run.py`: old states, the refusal by the baseline validator, the installation check | Module sizes, schema parity, documentation |
| AC-10 / CE-4 | All suites of `CLAUDE.md` on macOS, and the new process tests on Linux too | Isolation classes, temporary install with `--check` |
| AC-11 / CE-5 | Red-to-Green record for each ID | Calibration, Stage 3 review and PR evidence |

Affected behavior that is kept: test tiers, leases and deduplication of tests, diagnosis of real failures, `record-failure-cause`, output teeing and its limits, spawn-error kinds, forwarded `SIGINT` and `SIGTERM`, build output registration, `result` for every other event, `consume`, reconcile, resume-convergence, and every call of `verify-final-gate` without the new option.

## Implementation checks from the design review

- [ ] D10 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-flow.py result --request <req> --thread <tid> --incident <pause.json> and python3 -B plugins/t3-workflow/scripts/t3-test-gate.py abort-run --kill","expected":"Both commands return within the monotonic deadline plus small teardown slack (< deadline + 0.5s), never hang for 20s+, leave the pause report/stdout intact with a bounded stderr diagnostic on pause, and leave activeRun/recoverable intent consistent without sending unverified signals.","invariant":"Every cancellation trigger (pause, supersession, abort-run --kill) honors its single monotonic deadline across state reads, workflow-state lock waits, CAS retries, process snapshots, and signal waits, never blocking for _save_test_gate_cas's 20-second default timeout.","scenario":"Acquire an exclusive flock on <git-dir>/t3-workflow-state.lock in a separate process before invoking pause cancellation and abort-run --kill with a bounded monotonic deadline (e.g. 1.5s in test / 6.0s default) while a live managed run exists."}
- [ ] D5 [BLOCKER] {"entrypoint":"Run scripts/t3-test-gate.py record-failure-cause through the ordinary and legacy reclassification paths, then exercise Python completion and t3-cr-state.sh verify-final-gate --require-verified.","expected":"Each build correction is refused without mutating its source record. Both readers keep the diagnosed obligation open after the build pass and exclude the old diagnosed record on a new HEAD. A permitted verification correction and a typed build correction still succeed.","invariant":"An untyped source remains verification-only at every recorded tier. A build pass cannot discharge its historical obligation, and a pure build cannot be its corrected target.","scenario":"Seed eligible untyped pending and archived records, including an allowCommands-exempt test runner recorded as non-test. Change policy so the candidate correction is a pure heavy build. Separately retry an already diagnosed untyped failure as a build on the same HEAD with an unrelated genuine test pass present."}

The test for D10 is `tests/test_stale_run.py::test_lock_contention_honors_deadline`. The tests for D5 are `tests/test_build_evidence.py::test_untyped_failure_refuses_build_through_every_writer` and the shared fixtures in `test-t3-cr-state.sh`.

## Mandatory guards from the design review

**These guards are conditions for Stage 2, not suggestions.** D4 and D5 were reopened in most rounds, and the last correction of D4 is unreviewed, so its guard is the first independent check. Red writes their guards first, from `design.md`, before the implementation is visible.

- [ ] D1, I-7: test_stale_run: a command that leaves a background child and exits zero returns promptly with its pass; spawn errors keep kinds and exit codes, and a timeout wrapper keeps its group
- [ ] D2, I-6: test_stale_run: the canceller dies directly before and directly after TERM; both leave the same cancelled record
- [ ] D3, I-5: test_stale_run_flow: claim, unlock and override are refused while a living report holds the pause, and are free after the pause of a dead holder is handled
- [ ] D4, I-5: test_stale_run_flow: suspend an ungrouped report after its revision read, after its claim file and after a CAS conflict, publish a second report, grant an override and resume the first: at most one pause with its first fence revision, new lease and run survive; a delayed report of an earlier request changes nothing for the next one; a held state lock or an unfinishable predecessor leaves no right to a later pause; a claim file that cannot be created changes neither event, stdout nor exit status; plus the slot and crash table
- [ ] D5, I-2: shared fixtures for test_build_evidence and test-t3-cr-state.sh: old untyped failures at every tier, with a test runner exempted by allowCommands that a policy change makes a heavy build, stay open after a build pass with an unrelated test pass present and refuse a build correction; a new HEAD resolves them
- [ ] D6, I-8: test_stale_run_flow: stage3-final with a stale run and a diagnosed failure on the new HEAD admits the retry; a wrong base or missing convergence sends no signal; the strict call refuses until the retry passed
- [ ] D7, I-4: test_stale_run: with an injected signal function the baseline abort signals before the validator refuses; the installation check reports an old skill or hook path
- [ ] D8, I-5: test_stale_run_flow: a lease without issuedRevision is revoked after the blocked counter has changed the revision
- [ ] D9, I-4: test_process_identity: the exact identity string of an own process on macOS and Linux, stable over two reads and over exec
- [ ] D11, I-7: test_process_identity: a direct claim with the PGID of an independently started group records no identity, cancellation makes no signal call and the group survives; the existing direct-child abort passes
- [ ] D12, I-7: test_stale_run: a legacy record with a dead runner and a leader that started more than one second after startedAt is refused by plain abort-run and survives; the same for a run with unavailable identity
- [ ] D13, I-1: test_heavy_build: a trusted allowCommands entry gives host and child the same result as before the feature
- [ ] D15, I-3: test_stale_run: issue a same-HEAD override while an operator abort waits, run both closers in each order, one record and the new lease survives; an unchanged lease is dropped
- [ ] D16, I-2: test_build_evidence: after a repo-wide test pass a targeted unlock admits a different repo-wide build, a repeat of the build is refused by its exact key, and the shortcut still applies to tests

One more class is covered without a guard in the ledger:

- [ ] D14, I-3: `tests/test_stale_run.py`: record 21 replaces record 1, and no history size refuses a run.

## Verification

From the repository root, while working: the five new test files, `test_test_gate.py`, `test_invocation_error.py`, `test_flow.py`, `test_groups.py`, `test_project_groups.py`, `test_reconcile.py`, the `test_build_*.py` and `test_peer_inquiry*.py` files, `test_install.py`, `test_observation_isolation.py`, `test-t3-workflow-state.sh` and `test-t3-cr-state.sh`. On the final commit: every command in the Verification section of `CLAUDE.md`, including `replay.py verify-baseline`, the isolation acceptance runner for the new test files by name, and `install-skills.sh` with a temporary `--target`, then `--check` and `--uninstall`. Run the three process test files on Linux too, without Xcode.

No `REVIEW.md` exists, and no rule entry was requested.

## Rollback

Withdraw the commit of the pause, of the newer-state admission or of the classification. The rollback release keeps the optional keys, the verified `abort-run`, the completion of an existing intent and `finish_pause`. Before a return to a version from before the feature, finish or retire every task whose state has one of the new keys.
