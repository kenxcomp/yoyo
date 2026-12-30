# PRD: Heavy Build Deferral Gate and Automatic Stale-Run Cancellation

Target branch: `main`. Baseline: `288cc153e85bfb8043cdfc6f3af70f65f7cd1226`. Workflow tier: full TDD. CR tier: high-risk. Implementation and publishing are authorized.

The sections from "Goal" through "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Goal

Implement Task C (Heavy Build Deferral Gate & Automatic Stale Build Cancellation) in `plugins/t3-workflow` to eliminate wasted multi-config/Release build thrashing during intermediate development iterations and reclaim build slots immediately when a task pauses or advances to a newer HEAD/tree.

### Background & Empirical Bottleneck
In multi-task macOS/iOS builds (e.g., Kenotex 1.6.2 runs), `plugins/t3-workflow/policy/test_gate.py` (`_classify_xcodebuild`) currently classifies any `xcodebuild` command without `test`/`test-without-building` (such as `xcodebuild archive`, `xcodebuild build -configuration Release`, or heavy multi-config builds) as `non-test`, completely bypassing the `focused-only` test scope gate. In addition, although `activeRun` already tracks `{runId, pid, pgid, headSha, treeHash, ...}` and `abort_active_run` exists, stale builds/test runs bound to an older `headSha`/`treeHash` or a task paused on `decision.required` are not automatically cancelled and can continue holding scarce build slots/CPU.

### Locked Decisions
1. Heavy-Build Deferral Gate (`focused-only` -> `final-gate`):
   - Extend classification so heavy/release builds are no longer treated as unrestricted `non-test` during `focused-only`:
     - Built-in defaults: `xcodebuild archive` and `xcodebuild` invocations specifying `-configuration Release` (or release-like multi-config archive/release builds) classify as `task-full` (blocked/deferred during `focused-only`, allowed once in `final-gate`, or explicitly permitted via existing `--override` / documented escape hatch).
     - Preserve fast incremental debug compile/build checks (e.g., targeted `xcodebuild build` / `build-for-testing` with Debug/default configuration unless matched by project policy) so ordinary development feedback is not broken.
     - Extend `.t3-test-policy.json` (`test-policy.schema.json` + policy loader) with optional `heavyBuildPatterns` and/or `releaseBuildPatterns` (preserving full backward compatibility for existing `.t3-test-policy.json` files that omit these keys) so repos can classify custom heavy build commands (e.g., multi-target/distribution builds, Swift/Rust release builds, Xcode archives) as deferred `task-full` builds.
2. Automatic Safe Stale-Run Cancellation:
   - Automatically cancel a live `activeRun` (started by the managed test/build runner) in two clear triggers:
     (a) When the task pauses on `decision.required` (waiting for user/coordinator input so the paused task does not keep burning CPU or holding build slots);
     (b) When a new managed run starts in the same worktree/task and observes a live `activeRun` whose recorded `headSha` or `treeHash` is older/superseded by the current state.
   - Strict Process Safety (Zero Collateral Kill Risk):
     - Before sending ANY signal, verify process identity/ownership (valid positive PGID/PID, process/group still belongs to the recorded managed run and is NOT the current process/parent/unrelated reused PID — check process start time / command / PGID membership cleanly on macOS/POSIX; fail safe and refuse to signal if identity cannot be verified).
     - Signal escalation: send `SIGTERM` to the verified process group, wait a bounded grace timeout, and escalate to `SIGKILL` only if still alive and still matching verified identity; cleanly record cancellation status/reason in state and release lock/activeRun metadata.
3. Clean Modular Architecture:
   - `plugins/t3-workflow/policy/test_gate.py` is already ~3,700+ lines. Place the new heavy-build classification/policy helpers and stale-run verification/cancellation helpers in dedicated cohesive modules under `plugins/t3-workflow/policy/` (e.g. `heavy_build.py` and `stale_run.py`) with thin wiring in `test_gate.py` and hook/dispatcher integration points — do NOT bloat `test_gate.py` with large inline implementations.
4. Contract, Schema & Doc Sync:
   - Sync `plugins/t3-workflow/references/test-policy.schema.json`, `plugins/t3-workflow/references/test-scope.md`, and any affected hook/runner docs cleanly.

### Non-Goals
- Do NOT change machine-wide coding Worker WIP cap logic (already shipped in PR #57).
- Do NOT change CR `ui-light` test-only P2->P3 downgrade logic (already shipped in PR #56).
- Do NOT change repo-specific external lock scripts (e.g. Kenotex's `xcodebuild_lock.sh` or `xcodebuild` binary behavior itself) — this task operates purely inside `yoyo`'s `t3-workflow` policy/runner/lifecycle layer.
- Do NOT break existing `.t3-test-policy.json` files or existing `test_gate` / `test_test_gate.py` contracts.

### Remaining Assumptions
- Classify any new test files in the metrics isolation guard (PR #53).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Required Completion Evidence

- CE-1: New Red-to-Green unit and integration tests proving built-in heavy builds (xcodebuild archive, -configuration Release) and custom .t3-test-policy.json heavyBuildPatterns/releaseBuildPatterns are deferred during focused-only, permitted in final-gate or via explicit override, while ordinary debug incremental builds remain allowed and legacy .t3-test-policy.json files remain backward-compatible
- CE-2: New Red-to-Green tests proving automatic stale-run cancellation safely terminates a superseded live activeRun (both on decision.required pause and on newer headSha/treeHash launch) with SIGTERM -> SIGKILL escalation and refuses to kill when PID/PGID identity/ownership verification fails or matches current/unrelated process
- CE-3: New heavy-build and stale-run logic cleanly isolated in dedicated policy helper modules (not bloating policy/test_gate.py), with test-policy.schema.json and references/test-scope.md updated
- CE-4: Existing t3-workflow test suites (including test_test_gate.py, group/flow lifecycle tests, metrics isolation guard, replay verify-baseline, and install-skills.sh --check) pass cleanly on FINAL_SHA
- CE-5: Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=high-risk) converged cleanly, and GitHub PR opened against main with verified head == VERIFIED_SHA

## Verified Codebase Facts

Paths are relative to `plugins/t3-workflow/` at the baseline. Designers must verify what they build on.

- F-1. **Classification.** `policy/test_gate.py` `classify_segment` runs for each shell segment in this order: `allowCommands` (result `non-test`), `repoWidePatterns`, `taskFullPatterns`, `focusedPatterns`, `customRunners`, then built-in detectors. `_classify_xcodebuild` returns `non-test` for information flags (`-list`, `-version`, `-showBuildSettings` and similar) and for every command without a `test` action. Its list of actions lacks `install`, `installsrc` and `docbuild`, and `-exportArchive` is a flag, not an action. A command with a `test` action and `-configuration Release` gets a test tier today. Command wrappers (`xcrun`, `env`, `time`, `nohup`, shells with `-c`) are peeled before this step.
- F-2. **Tier effect.** `_evaluate_segment_in_ctx` allows `non-test` and `focused`, always refuses `task-full` and `repo-wide` for a child delegate, and otherwise requires a valid lease for the exact HEAD. A raw heavy command under a lease is refused by the hook with `FINAL_GATE_REQUIRES_MANAGED_RUN` and must go through `scripts/t3-test-gate.py run -- <command>`. `grant-override --reason` is the existing override; it creates a lease with purpose `override`. There is no literal `--override` flag. Workspaces without an active workflow state, and tasks in stage `completed` or `cleaned-up`, are not governed.
- F-3. **Policy loading.** `validate_policy` refuses unknown keys, and `load_policy` then silently drops that whole layer. For a governed task the project file is read only from the commit `expectedBaseSha`. Layers are merged by `_merge_policy`: pattern lists are appended. User-level policy is in `~/.config/t3-workflow/test-policy.json`. An older installed plugin version that reads a file with a new key drops the project layer.
- F-4. **What is recorded.** Only a run that `t3-test-gate.py run` starts under a valid final-gate or override lease creates `testGate.activeRun` (`claim_active_run`). It holds `runId, pid, pgid, headSha, treeHash, tier, suiteKey, commandHash, commandSummary, startedAt` (seconds, UTC). `pid` is the runner itself, whose process group is that of the calling shell or agent. `pgid` is 0 until `run_managed_with_tee` (`policy/invocation_error.py`) has started the command with `start_new_session=True` and calls `update_active_run_pgid`, which ignores a state error. The command is then the leader of its own session and group. Descendants can leave that group. A focused run or a Debug build outside a lease has no record.
- F-5. **State validation.** `scripts/t3-workflow-state.sh` validates `testGate` and `activeRun` with closed key lists in embedded Perl, and backfills `pid`, `pgid` and `suiteKey` of legacy records. `references/workflow-state.schema.json` documents the same shape. An older installed version refuses a state with unknown keys. Precedents for optional keys are `actualTier`, `gateRevision` and `buildRootId`. `communication/evidence.py` and `inquiry/gates.py` read the section. `communication/state.py` leaves `testGate` out of the state fingerprint.
- F-6. **State writes.** `_mutate_host_test_gate` reads, runs a mutator and writes with compare-and-swap on `revision`, up to five times. The mutator holds no lock while it runs, and may run again. `_require_host_context` refuses a child delegate process.
- F-7. **Existing abort.** `abort_active_run` with `--kill` sends `SIGTERM` to the recorded group and to the recorded runner without an identity check, waits up to three seconds, never sends `SIGKILL`, and clears the lease. `_active_run_is_alive` is true if either ID exists, so a reused ID looks alive.
- F-8. **The cancelled runner is alive.** The runner forwards `SIGTERM` and `SIGINT` to the group and then calls `settle_active_run`. A nonzero exit revokes the lease and writes `pendingFailureDiagnosis`, which blocks every later unlock, override and claim until `record-failure-cause`. If `activeRun` is already gone, settling raises `UNVERIFIED_PASS_REQUIRES_ACTIVE_RUN`. A cancellation therefore races with the settlement of the same run.
- F-9. **Where a live old run blocks today.** `claim_active_run` and `unlock_final` refuse with `RUN_ALREADY_IN_PROGRESS`. `grant_override` does not look at `activeRun`. A lease is bound to HEAD, so a new HEAD always needs `unlock-final` or `grant-override` before a managed run can claim. A cancellation that exists only in `claim_active_run` is therefore unreachable after `unlock-final`. `treeHash` is the tree of the commit; a claim requires a clean working tree. A stage change is refused while `activeRun` is set.
- F-10. **The pause.** A Worker reports `decision.required` with `scripts/t3-flow.py result --incident FILE [--deliver]`, from its own worktree, for grouped (`continuation.publish_normal_result`, `publish_human_direct_event`) and ungrouped tasks. The command holds flow locks while it writes the receipt, and delivers the wake after it releases them. The same command can be replayed. Later the Dispatcher consumes the event in another process and usually another worktree (`delivery.consume`, `reconcile.py`, both through `apply_event_transition`), which also frees the WIP slot of the task.
- F-11. **Lock order.** `communication/group_store.py` ranks `workflow_state` before `group` and `task`. Writing `testGate`, waiting for a process or starting another process must not happen while a group, task or receipt lock is held.
- F-12. **Evidence.** A passing managed run is stored in `verifiedFullRuns` with tier `task-full` or `repo-wide` and the real tier in `actualTier`. `t3-cr-state.sh verify-final-gate --require-verified` and the same-HEAD deduplication read it. Block messages and hints speak of "test run".
- F-13. **Process facts on macOS.** There is no `/proc`. `ps -o pid=,ppid=,pgid=,lstart=,command= -p` gives a start time in seconds and depends on locale and time zone. A process group ID is not reused while a member of the group exists. Linux must work too. Tests must run on both without Xcode.
- F-14. **Test isolation.** `tests/test_observation_isolation.py` fails for a test class that is not classified. `tests/run_isolation_acceptance.py` treats `policy/test_gate.py` and `policy/test_scope.py` as runtime modules by name.
- F-15. **Existing tests that touch this area.** `tests/test_test_gate.py` (`ClassifierTests`, abort with `--kill`, claims with a foreign `pid` and with a dead one, legacy records without IDs, forwarded `SIGINT`), `tests/test_invocation_error.py`, `tests/test_peer_inquiry_*.py`, `tests/test_flow.py`, `tests/test_groups.py` and `tests/test_build_*.py`.

## Requirements

- R-1 **Built-in heavy builds.** In a governed host worktree under `focused-only`, `xcodebuild` with the `archive` action and `xcodebuild` that builds with an explicit Release configuration are `task-full`. The rule holds for each argument order, letter case that Xcode accepts, wrappers, compound commands and several actions in one command. The design lists the exact forms, including build setting overrides, release-like configuration names, `install` and `-exportArchive`, and gives a reason for each. Information queries stay `non-test`.
- R-2 **Never weaker.** A command that is `repo-wide` or `task-full` today never gets a lower tier through this feature. A `test` action with a Release configuration is at least `task-full`.
- R-3 **Debug stays free.** `xcodebuild build`, `build-for-testing`, `analyze` and `clean` with a Debug or no explicit configuration stay `non-test`, as do `swift build`, `cargo build` and other build tools without a matching project pattern.
- R-4 **Policy keys.** `heavyBuildPatterns` and `releaseBuildPatterns` are optional lists with the limits of the other pattern lists. They work in the user layer and in the project layer, are appended across layers, and classify a match as `task-full`. The design fixes their precedence and the difference in meaning between the two keys. Files without the keys load and classify as before. The documentation says what an older plugin version does with a file that has them.
- R-5 **Escape hatches.** A deferred build can run (a) once per lease run in the final gate, (b) through `grant-override`, (c) through an `allowCommands` entry of the trusted policy. The block message names the build as a deferred heavy build and names the next step. A child delegate gets no new way to run one.
- R-6 **Evidence stays honest.** A heavy build that passes is recorded as what it is. It must not serve as proof that tests ran. The design states how this works with deduplication, `--require-verified` and existing records.
- R-7 **Trigger on pause.** After a `decision.required` result is durably recorded, the live `activeRun` of that task is cancelled, for each way a Worker can report the pause (F-10). Cancellation never prevents, delays without bound or changes the pause report. A replay of the command is harmless. Other events do not cancel.
- R-8 **Trigger on a newer state.** When a new managed run is about to start and a live `activeRun` belongs to another commit or tree than the current one, that run is cancelled and the new run continues without a manual `abort-run`. This must work on the real path through `unlock-final` and `grant-override` (F-9). A live run for the same HEAD and tree is never cancelled by this trigger and still refuses the new run.
- R-9 **Identity before each signal.** Each signal, also each repeated and each escalated one, follows a fresh check that the target is the recorded run. The check covers: positive IDs, not 0 or 1, not the own process, group, session or any ancestor, and a start identity recorded at the time of the claim or spawn that still matches. Missing, unreadable, ambiguous or legacy identity means no signal. The check covers a dead group leader with living members, a reused PID or PGID, and a process of another user. The remaining gap between check and signal is as small as POSIX allows and is documented.
- R-10 **Escalation.** `SIGTERM` to the verified group, a bounded wait, then `SIGKILL` only if the same verified group still lives, then a second bounded wait. The total time has a documented upper limit. A run that survives, or cannot be verified, stays recorded as `activeRun`, and the caller gets a clear refusal and next step.
- R-11 **Clean end state.** After a cancellation `activeRun` is empty, no `pendingFailureDiagnosis` and no failure evidence exists for the cancelled run, and the state holds a bounded record of the cancellation with run, HEAD, reason, outcome and time. The race with the settling runner (F-8), with a new claim and with a parallel cancellation ends in the same state. A run that finished by itself before the cancellation keeps its real result. The cancelled runner reports a cancellation instead of a test failure and exits nonzero.
- R-12 **Lease.** The design states what happens to the lease in both triggers. The cancellation for a newer state must not destroy the lease that the new run needs. A paused task does not keep an unused lease in a way that surprises after the resume.
- R-13 **One implementation.** `abort-run --kill` uses the same verified signalling. Its documented interface and the behavior that existing tests fix stay valid.
- R-14 **Compatibility.** States and policies from before this feature load. An `activeRun` that an older version wrote is never signalled automatically. The design states what an older plugin version does with a new state, and prefers a shape that keeps mixed versions working or fails closed with a clear message.
- R-15 **Structure.** New logic is in cohesive modules under `policy/` of at most 500 lines each. `test_gate.py` gets only thin wiring. Module names must not look like test entry points.
- R-16 **Documentation.** `references/test-policy.schema.json`, `references/workflow-state.schema.json`, `references/test-scope.md`, the plugin READMEs in English and Chinese, and the affected skill and stage references describe the behavior.

## Acceptance Criteria

- AC-1 (CE-1): through the real hook and CLI, archive and Release builds are refused in `focused-only` with a heavy-build message, run once through `run` in the final gate and with an override, and are refused for a child delegate.
- AC-2 (CE-1): Debug and default builds, information queries, `swift build` and `cargo build --release` without a pattern stay allowed in `focused-only`.
- AC-3 (CE-1): both new policy keys work from the pinned project file and the user file, bad values are refused like other lists, and legacy files give the same result as before.
- AC-4 (CE-2): with a real process tree, a `decision.required` result ends the running command and its group, the receipt and wake are unchanged, and no diagnosis is pending.
- AC-5 (CE-2): with a live run on an older commit, a new commit, an unlock and a managed run complete without manual steps, and the old tree of processes is gone. The same HEAD still refuses.
- AC-6 (CE-2): a command that ignores `SIGTERM` is ended by `SIGKILL` within the limit.
- AC-7 (CE-2): for each failed identity check (reused PID or PGID, wrong start time, own group, ancestor, missing or legacy identity, unreadable process table) no signal is sent, the foreign process survives, and the state keeps the record.
- AC-8: the races in R-11 end in the stated state in tests with controlled interleaving.
- AC-9 (CE-3): module sizes, schemas and documents match R-15 and R-16.
- AC-10 (CE-4): the existing suites pass without weakened assertions, and new test classes are classified in the isolation guard.
- AC-11 (CE-5): per-ID Red-to-Green proof, calibration, review and PR evidence as required by the workflow.

## Business Behavior Map

| Behavior | Kind | Owner | Coverage |
| --- | --- | --- | --- |
| Archive or Release build in `focused-only` | changed: deferred instead of allowed | new heavy-build module | AC-1 |
| Debug build, information query, other build tools | retained | classifier | `ClassifierTests`, AC-2 |
| Test tiers, leases, deduplication, diagnosis of real failures | retained | `test_gate.py` | `test_test_gate.py`, `test_invocation_error.py` |
| Project and user policy files | retained, with two optional keys | policy loader | AC-3 |
| Pause on `decision.required` | retained, and it also ends a live managed run | `t3-flow.py result` | `test_flow.py`, `test_groups.py`, AC-4 |
| New managed run while an older one lives | changed for another HEAD or tree: cancel and continue; retained for the same one: refuse | new stale-run module | AC-5 |
| `abort-run`, with and without `--kill` | retained, with verified signals and escalation | new stale-run module | `test_test_gate.py`, AC-6, AC-7 |
| Build output registration | retained | `buildoutputs/` | `test_build_*.py` |

Nothing is retired. No UI changes.

## Open Technical Questions For The Design

These are engineering choices, not product questions: the exact list of release-like forms, the precedence of the new pattern lists, the shape and place of the identity and cancellation records in the state, who clears `activeRun` in the race with the runner, where the pause hook sits in `t3-flow.py`, where the check for a newer state sits so that `unlock-final` does not block it, the grace times, and how a heavy build is kept apart from test evidence.
