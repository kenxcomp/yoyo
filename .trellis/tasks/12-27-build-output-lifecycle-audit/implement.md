# Execution plan: build output lifecycle and disk audit

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-19). Section numbers below refer to it. Paths are relative to `plugins/t3-workflow/` unless they start with `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` section 2 holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes them through `--scope-brief`. `kerrigan/` belongs to a parallel task and is not touched. No step deletes build output, and no test reads a real user folder.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/build_output_support.py`, `tests/test_build_registration.py`, `tests/test_build_settlement.py`, `tests/test_build_correction.py`, `tests/test_disk_audit.py` | Business tests through the real commands: `scripts/t3-workflow-state.sh`, `scripts/t3-test-gate.py`, `scripts/t3-flow.py`, with real Git and real processes |
| Blue | `buildoutputs/`, `communication/cleanup_correction.py`, the files in the table of section 7, `tests/test_build_outputs_unit.py`, `tests/test_install.py`, `references/`, `skills/`, READMEs, `docs/agent-architecture.md` | Implementation, unit tests, documentation |

The lists do not overlap. Blue may change `tests/test_install.py` only for the new package. All other existing tests stay frozen. If one must change, the commit names the fixture and the reason.

Red tests use only commands, exit codes, output shapes and files. These interfaces are frozen in step 1: options, finding codes, `action` values, receipt fields, state fields and the JSON of the audit. Races use a barrier in a helper process that holds the real lock, or a test-only patch in a child process. No production option exists only for tests. `--system-root` is a documented option.

## Steps

Each step ends with green suites and one commit. The numbers are those of section 9.

1. **Contract and readers.** Freeze the interfaces and the test IDs in the TDD contract. Red writes the tests and records the baseline. Blue extends the validators and both schemas, and nothing writes a new key. This commit is the rollback target, so its suites run alone once.
2. **Identity and upsert.** `paths.py`, `buildRootId` written by `init` and by `ensure-build-root-id`, marker, merge rules, lock deadline, `build-root`, fingerprint and stage-card rules. The fingerprint rule comes before any hook write.
3. **Measure and reconcile.** `scan.py`, `reconcile.py`, `build-outputs` with verdicts and the bounded draft.
4. **Settlement and correction.** Findings in `cleanup-receipt`, the check in `settle-cleanup` with the lock order state, group, receipt, then `cleanup_correction.py`, the wake rule, the retirement readers and `--extend-correction`. Write the state table of 5.4 as a table-driven unit test first. This step has the highest risk and gets its own review before step 5.
5. **Hook and wrapper.** Run the live probe of check D18 first. Then `detect.py`, `register.py`, the lookup after `completed`, and warnings.
6. **Audit.** The unchanged-tree test first, then discovery, the category table, measuring and both output forms.
7. **Documentation and installer.** The cleanup and Dispatcher skills, references, both plugin READMEs, both root READMEs and `docs/agent-architecture.md`, English and Chinese together. Remove each new runtime file once and confirm that the installer check fails.
8. **Final proof.** Merge Red first and confirm Red, merge Blue and confirm Green for each ID. Run the race tests 20 times in a row on macOS. Run the verification below on the final commit.

## Test and acceptance mapping

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1 | `test_build_registration.py`: old and new rows, finished rows, reopen, path aliases | Merge table |
| AC2, AC3, AC4 | `test_build_registration.py`: three payload formats, host and delegate, warnings, locked, damaged, read-only and slow state | Flag, `cd` and expansion tables, key function |
| AC5, AC6, AC7 | `test_build_settlement.py`: S4, S6, evidence, held lock, unchanged tree | One case per finding code and verdict |
| AC8 | `test_build_settlement.py`: old receipts, pending and finished settlements. `test_build_correction.py`: all regression cases for correction and retirement | State table of the correction |
| AC9, AC10 | `test_disk_audit.py`: all categories in two repositories, snapshot, limits | Category table, attribution |
| AC11 | Every suite in the root `CLAUDE.md` | `test_install.py` |

The additional regression cases of section 10 are part of the contract and get test IDs in step 1.

**Retained behavior at risk:** test gate decisions, plan guard, stop-debt guard, wake delivery, two-step settlement and replay, sidebar archive and tidy, peer inquiry, Coordinator retirement, cross-repository tasks.

## Guards for recurring review classes

Each row is mandatory. The named class of tests may live in any file of its owner, but the scenario must exist.

| Class | Invariant | Guard test |
| --- | --- | --- |
| D1 | I-16 | CorrectionTests: a Dispatcher receipt of a local remote-legacy task with findings is stored, corrected and settled |
| D2 | I-12 | CorrectionTests: retirement next with a receipt that settle-cleanup restores (continues) and with a malformed active receipt after the run ended (halts), and the crash matrix over attempt, bound run, active receipt and refused file |
| D3 | I-6 | VerdictTests: a row written by the step 1 code inside a managed cache of another repository gives keep, and rows can be finished after --renew |
| D4 | I-13 | SettlementTests: manual upsert, init --force and reset raced against the write of the settlement |
| D5 | I-11 | RetirementCorrectionTests: the final summary names the removed child and branch of the first run exactly once |
| D6 | I-7 | PlanGuardTests: a manual promotion, completion or reopening of a hook row voids an approval, and a hook row does not |
| D7 | I-19 | WrapperTests: --cwd in another managed checkout with a relative output, a command refused by scope, a refused lease |
| D8 | I-14 | SettlementTests: a rebuilt cleaned path settles only with the row retained, and the preflight has no leftover |
| D9 | I-15 | BuildRootTests: the command named in the warning works in an eligible completed host and is refused after a cleanup intent |
| D10 | I-10 | AuditTests: temporary HOME and system root, count and age of the external folders, unchanged tree |
| D11 | I-13 | StateGenerationTests: init --force and reset with a fixed clock never reach the earlier managed root |
| D12 | I-16 | SettlementTests: 4097 retained caches outside the managed root and a scan without any result settle as unverified for both receipt writers |
| D13 | I-8 | ScanTests: a blocked file operation returns within the limit and is marked as partial |
| D14 | I-9 | RollbackTests: the code of step 1 reads a settled receipt with all new fields |
| D15 | I-17 | HookWarningTests: two existing free-form folders with one key, the second warning names the first |
| D16 | I-8 | SettlementTests: a computed managed root without a valid marker gives root_unproven and is never scanned |
| D17 | I-18 | AuditTests: one test per line of the category table, a replacement with the same createdAt in the same and in a recreated worktree, a replacement written by the step 1 code |
| D19 | I-19 | HookPathTests: fixture command records the received path for each quoting form and for nested shell text, through the hook and run --command |

## Implementation checks from the design review

- [ ] D18 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-test-gate.py hook --harness <claude|codex|antigravity> and live Claude/Codex/Antigravity PreToolUse invocation","expected":"Exit code is 0 with no decision/permissionDecision field; each enabled harness accepts the warning payload without marking the hook failed; Antigravity stdout remains '{}'; and ~/.t3/scratch/build/v1 marker creation either succeeds or fails open without blocking the command.","invariant":"Allowed PreToolUse warnings never emit decision or permissionDecision, exit 0, do not trigger hook failure reports on enabled harnesses, and managed-root creation under ~/.t3/scratch/build/v1 succeeds or degrades gracefully under sandboxed execution.","scenario":"Execute an allowed xcodebuild command without -derivedDataPath and an allowed xcodebuild command targeting ~/.t3/scratch/build/v1/... in a managed worktree on each installed harness."}

The last fix of D19 (nested shell text) was made after the final review round, so its guard test and the review of step 5 are its only independent check.

D18 needs live harnesses. A harness that is not installed or not enabled is reported as not verified, never as passed.

## Verification

Run every command of the section Verification in the root `CLAUDE.md` from the repository root, then the installer with `--target` on a temporary directory, `--check` and `--uninstall`. During steps 2 to 6, the smallest useful scope is the new test files with `test_groups`, `test_settlement`, `test_test_gate`, `test_transport`, `test_stop_guard`, the `test_retirement_*` files and `scripts/test-t3-workflow-state.sh`.

## Rollback

Section 8 applies. Hook, settlement check and audit can be reverted one by one. Finish open corrections before reverting the settlement check. Do not go back beyond step 1 once a new key was written.
