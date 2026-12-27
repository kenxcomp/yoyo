# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Effective PRD**: `4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Dirty Since Step-Back**: `3` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`ae8dae4353bf5b0f3683fe8d499ccf4868ef05cf4799305e2fefe7c8e3270b91`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`2b2b5c5fd31fe8cb43c70e30a7fba6afa29c8308f74a98b0cda89d940456423d`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`5962b37480a875e173a2409c986d4041f781c2c21dc88c655ab8323d922727b0`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`55a6896184a65a50fc225af5aa20bd6a0a42bcf10319e4bd63b9dec2fbb3e386`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`967df4fe882eadb8e017428155cc64625c39150cd5f2d0351d747c5cf896b4a6`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Round 6** (`incremental` / `incremental`): verdict=`dirty`, design=`cf37b99454cd1e251ce6bc72b5aea051baf694a5d0176c184dcaa7a6d6567500`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`
- **Round 7** (`incremental` / `incremental`): verdict=`dirty`, design=`7fc72e9ee748c5e326b190c4808afdf15fe613ceab0fe70e49219e81f93e72d0`, prd=`4844c3fb26fc72a0b861ddfc606719f765401137f6161c85cdd882ebad2540c2`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Refusing cleanup-receipt on findings deadlocks Dispatcher-authored receipts for local remote-legacy cross-repo tasks
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 5.3 runs full reconciliation and refuses the write in cleanup-receipt for every local receipt with buildOutputs and gitStatusClean: true, while Section 5.6 treats remote-legacy tasks with a local declared cross-repo target as local tasks. In group_receipts.py, remote-legacy receipts can only be published by the Dispatcher (--from-dispatcher) after the Worker run has already ended, and settle_cleanup requires the receipt file to exist on disk before it can open a correction. Refusing a --from-dispatcher write in cleanup-receipt therefore prevents the receipt from ever being written, blocks settle_cleanup from opening a correction, and blocks bind_cleanup_run from rebinding a follow-up Worker run. The design reconciles a locally checkable new-format receipt before publishing it. A local cross-repository task uses remote-legacy transport, so the Dispatcher performs that publication after the Worker has ended. A refusal leaves no sidecar, and the only specified procedure for opening a correction starts in settle-cleanup with a bound receipt and refused digest. The same gap blocks a correction to an already Dispatcher-verified sidecar when the correction itself fails publication. Section 5.3 refuses to write a receipt with findings and justifies this with a correction in the same Worker run. The correction protocol in 5.4 opens only in settle-cleanup, and it needs a stored refused receipt and its digest. For remote-legacy tasks the Dispatcher writes the receipt after the Worker run has ended, so no run is left to correct it. The refused write leaves no receipt file, settle-cleanup then fails on the missing file before it can open a correction, and bind-cleanup rejects any new run because no correction is open.
- **Disposition Note**: The refusal at cleanup-receipt is removed. The command always stores a well-formed receipt and only reports findings, so settle-cleanup always has a receipt to judge (5.1, 5.3). Missing reasons and contradictions are findings, not shape errors.
- **Codified**: `I-16` | guard=`CorrectionTests: a Dispatcher receipt of a local remote-legacy task with findings is stored, corrected and settled`

### D2 [BLOCKER] **[RECURRING]** — Correction-run fencing gaps allow stale refused receipts to settle, block early correction receipts, and stall retirement error detection
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The shared lock closes the rename-and-restore race. The new requirement that both names be absent suppresses the existing terminal outcome for an idle, completed attempt-zero run with a malformed or misbound active sidecar. Each subsequent retirement next can return the same wait, while settle-cleanup rejects the sidecar.
- **Rounds Seen**: 1, 2, 3, 4, 5, 6
- **Pattern**: The design introduces an open correction record on cleanupIntent and correctionAttempt on receipts, but only specifies attempt checks in cleanup-receipt and history tolerance for prev['cleanupRunId']. Across settle_cleanup, early pre-rebind writes in write_cleanup_receipt, bind_cleanup_run, and retirement/phases.py, existing logic still treats the refused run's cleanupRunId or stale on-disk receipt as valid, allowing a correction run that deletes files without publishing a new receipt to settle on the refused receipt, rejecting early run-2 receipts before bind-cleanup, accepting stale run-1 bind retries, and hiding missing correction receipts during Coordinator retirement.
- **Disposition Note**: The reading under the lock uses the existing validity check, so a malformed receipt halts as today (5.5).
- **Codified**: `I-12` | guard=`CorrectionTests: retirement next with a receipt that settle-cleanup restores (continues) and with a malformed active receipt after the run ended (halts), and the crash matrix over attempt, bound run, active receipt and refused file`

### D3 [BLOCKER] **[RECURRING]** — Observed build destinations need a separate deletion eligibility rule
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Section 3.3 specifies that `build-root --renew` writes a new `buildRootId` (ID2) and registers the old root (`~/.t3/scratch/build/v1/<repo>/<ID1>`) as an unclassified `active` row in the same atomic write (and any earlier child rows under `<ID1>` also stay in `ownership.buildOutputs[]`). During cleanup, Section 5.2 (`row_mismatch`) requires the Worker to update every `active` row and every existing path to `cleaned` or `retained`, and `upsert-build-output` is the sole writer of `ownership.buildOutputs[]` because `patch` rejects `ownership` (`scripts/t3-workflow-state.sh:772`). Because Section 3.2 states that `upsert-build-output` 'refuses every path below `~/.t3/scratch/build/v1` that is not in the root with the `buildRootId` of this state, for every caller and class', the cleanup Worker is unconditionally blocked from transitioning the renewed old-root row (or pre-renew child rows) out of `active`, permanently deadlocking settlement on `row_mismatch` and violating I-14 and I-16. The supported reader-only rollback preserves managed roots and receipts. That revision reads the new data but precedes the proposed foreign-root write guard. While it is installed, another repository can record a retained three-field row under a preserved managed cache. Reinstalling the feature preserves that valid row, and the positive verdict checks other tasks only in the cache owner's repository. The round 3 fix for D3 added this refusal and exempts only the single write in which the renewal registers the old root. It does not cover the later cleanup. The Worker must set the old rows to cleaned or retained, because row_mismatch fires while a row is active, even if its path is gone, and a retained receipt entry explicitly does not resolve row_mismatch. The Worker cannot make that write. Every correction then fails for the same reason until the limit, and each extension fails as well. This contradicts I-14, I-16 and the statement in 5.2 that a correction can always succeed without a deletion.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: An explicit output argument proves where a command intends to write. It cannot establish exclusive ownership of an existing directory or everything beneath it. The hook classifies free-form Xcode and SwiftPM destinations as caches. The cleanup path consumes the same registry and can recursively remove a parent that contains preserved evidence or an output owned by another task. The design also leaves it possible to record that deletion as successful when the evidence row is absent from the receipt.
- **Disposition Note**: The positive verdict is removed. build-outputs only filters, and the existing exclusivity checks of the Worker stay for every row. The foreign-root rule covers new rows only (3.2, 3.5).
- **Codified**: `I-6` | guard=`VerdictTests: a row written by the step 1 code inside a managed cache of another repository gives keep, and rows can be finished after --renew`

### D4 [BLOCKER] **[RECURRING]** — Registration and settlement lack a shared lifecycle fence
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The generation check fixes delayed automatic writes into replacement states. Manual upserts and state replacement still have reachable write paths after the final digest read and before organizePending is persisted. The design calls such a write a post-settlement build even when the state mutation commits first.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: A completed-task hook can check that cleanup has not started, pause, and append after the Dispatcher freezes the cleanup intent. The explicit build-root command has no equivalent lifecycle restriction. Settlement can then accept a scan of the old manifest because its final comparison covers the receipt, run, and intent but omits the state and root proof used by the scan. The same write path can target a replacement state at the same Git path.
- **Disposition Note**: settle-cleanup holds the state lock, with a limit, around the last comparison and the group write (5.3).
- **Codified**: `I-13` | guard=`SettlementTests: manual upsert, init --force and reset raced against the write of the settlement`

### D5 [SHOULD_FIX] **[RECURRING]** — A retirement correction cannot rerun the original cleanup input check after a valid first pass
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Skipping the original digest check makes the report-only run possible, but a correction that truthfully removes no children or branches can submit empty lists. On overwrite, the final summary loses the actual removals from the first cleanup.
- **Rounds Seen**: 1, 2
- **Pattern**: The retirement command freezes a digest of the pre-cleanup inputs. The first Worker can legitimately change a registered output's disposition and then fail settlement on a separate unregistered cache. A corrective Worker that follows the existing cleanup entry point compares the post-cleanup manifest with the original digest and must return gitStatusClean false. Counting extra runs fixes the later retirement comparison but leaves this earlier refusal unresolved. A retirement freezes payload.inputDigest in the task.settle command, and the cleanup skill makes the Worker compare it before it deletes, closes or patches anything. The digest covers the whole ownership block and the child worktrees. The first cleanup run legitimately changes dispositions and removes children, so the same comparison in the correction run reports changed inputs. The skill then orders the Worker to delete nothing and to send gitStatusClean false, which retirement turns into a halt. The design reuses the same command and gives no replacement for this check.
- **Disposition Note**: A correction receipt is cumulative. The command itself carries the removals of the refused receipt over (5.4).
- **Codified**: `I-11` | guard=`RetirementCorrectionTests: the final summary names the removed child and branch of the first run exactly once`

### D6 [SHOULD_FIX] **[RECURRING]** — upsert-build-output merge preserves source='hook' on manual edits, contradicting fingerprint() drift semantics
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 3.1 defines source with only one value ('hook'), Section 3.2 preserves all omitted optional fields during upsert-build-output merges, and Section 3.4 excludes rows with source: 'hook' from communication/state.py:fingerprint while claiming 'Manual changes still count as drift.' Because manual callers omit source, any subsequent manual edit to a hook-registered row (such as promoting cache to evidence or changing disposition/platform/role) keeps source: 'hook' and remains invisible to plan_guard, check_transition, and standing/workflow_subject.py. The proposed merge preserves omitted optional fields, including source. A manual promotion to evidence, a disposition change, or an explicit reopening of a hook-created row therefore keeps source set to hook. Excluding that entire row from the fingerprint hides the manual mutation from the same approval and handoff readers the design promises to keep sensitive to manual changes.
- **Disposition Note**: Only active hook rows leave the fingerprint. Manual changes remove source or end active, so they count. A pure disposition change keeps source because of same_manifest (3.2, 3.4).
- **Codified**: `I-7` | guard=`PlanGuardTests: a manual promotion, completion or reopening of a hook row voids an approval, and a hook row does not`

### D7 [SHOULD_FIX] **[RECURRING]** — Unwrapping t3-test-gate.py run in cmd_hook registers outputs for denied inner commands and ignores --cwd and compound --command
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: policy/test_gate.py classifies every t3-test-gate.py invocation as non-test (allowed: True) and defers actual evaluation of the inner command to cmd_run. Section 4.1 item 4 unwraps t3-test-gate.py run -- and --command inside cmd_hook on the allowed branch without evaluating whether cmd_run will allow the inner command or honoring run's --cwd and compound --command shell expansion. As a result, a wrapped command that cmd_run subsequently denies (exit 42, e.g. repo-wide test in focused-only mode or expired lease) still registers build outputs into ownership.buildOutputs[], violating Section 4.1 item 2 and PRD R2.1, and --cwd / --command relative paths resolve against the wrong directory or worktree. The hook sees the outer wrapper as allowed before the wrapper evaluates the inner command. Unwrapping the text in the hook does not provide the effective execution directory, exact argument semantics, or result of the lease claim. With an explicit wrapper cwd and a relative output, the hook can associate the path with the launching checkout instead of the executing checkout. The outer hook can also register an invocation that fails before execution.
- **Disposition Note**: The hook no longer unwraps the wrapper. cmd_run registers at its execution boundary with the arguments and directory it executes (4.1 item 4).
- **Codified**: `I-19` | guard=`WrapperTests: --cwd in another managed checkout with a relative output, a command refused by scope, a refused lease`

### D8 [SHOULD_FIX] **[RECURRING]** — Unreconciled active state dispositions leak into peer inquiry and retirement leftovers, contradicting Section 3.4
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — When a cleaned cache is rebuilt, the proposed correction can add a retained entry with a reason and leave the row cleaned. Settlement then accepts the explanation, but a subsequent retirement preflight still flags the existing directory.
- **Rounds Seen**: 1, 2
- **Pattern**: Section 3.4 leaves retirement/preflight.py:leftovers, retirement/plan.py:stays, and inquiry/gates.py:_check_records unchanged and states that kept evidence therefore requires disposition: 'retained' at cleanup. However, Section 5.2 treats an evidence row omitted from the receipt as a non-blocking note and never verifies that registered build-output rows (evidence or cache) have transitioned out of disposition: 'active' in t3-workflow-state.json. A settled task can thus retain active rows in workflow state, causing peer inquiry to permanently report IN_USE ('resource_active') and retirement leftovers() to flag preserved evidence or retained caches as uncleaned leftovers.
- **Disposition Note**: row_mismatch replaces row_active: an existing path needs the row disposition retained (3.2, 5.2).
- **Codified**: `I-14` | guard=`SettlementTests: a rebuilt cleaned path settles only with the row retained, and the preflight has no leftover`

### D9 [SHOULD_FIX] **[RECURRING]** — Managed-root symlink proof and delegate build-root CLI contract break on macOS and child worktrees
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Section 3.3 promises the hook's lifecycle conditions for build-root, and section 4.5 tells the agent to run it as the fallback during an eligible manual QA build. The named build-root context resolver returns no context in that exact stage.
- **Rounds Seen**: 1, 2
- **Pattern**: Section 3.3 pairs 'no path component is a symlink' with 'There is no environment override. Tests set HOME', which fails on macOS whenever HOME traverses a system symlink (e.g., tempfile.mkdtemp() under /var/folders where /var -> /private/var) or a user-symlinked scratch directory, whereas the repo's standing/location.py canonicalizes the base root first and enforces O_NOFOLLOW beneath it. In addition, Section 3.3 specifies that t3-flow.py build-root --platform P --role R suffixes role for delegate worktrees and registers the row, yet Section 2 forbids buildoutputs/ from importing policy, scripts/t3-flow.py has no delegate-to-host discovery (only state.snapshot(cwd), which fails in delegate worktrees lacking a local t3-workflow-state.json), build-root's registered kind/class flags are unspecified, and appending a delegate suffix to a valid 48-char role exceeds Section 3.1's 48-char slug limit.
- **Disposition Note**: One lookup, register.output_context, serves hook, wrapper and build-root (2, 3.3, 4.4).
- **Codified**: `I-15` | guard=`BuildRootTests: the command named in the warning works in an eligible completed host and is refused after a cleanup intent`

### D10 [SHOULD_FIX] **[RECURRING]** — disk-audit omits system-path isolation for CoreSimulator runtimes and leaves DerivedData count/age out of the JSON contract
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 6 includes 'CoreSimulator devices and runtimes' and 'Global DerivedData count, age and size' in external consumers, while Sections 3.3 and 10 rely solely on temporary HOME for test isolation. On macOS, CoreSimulator runtimes live outside HOME under system-level /Library/Developer/CoreSimulator/, so running CLI tests with HOME=<tmp> would read the host machine's real Simulator runtime images—violating PRD R5.2 and breaking AC9/AC10 determinism. Moreover, the versioned JSON schema example in Section 6 omits fields for DerivedData directory count and age required by PRD Locked Decision 4(d) and R4.1.
- **Disposition Note**: Exact external folders, --system-root for isolation, and count and age fields in the JSON contract (6).
- **Codified**: `I-10` | guard=`AuditTests: temporary HOME and system root, count and age of the external folders, unchanged tree`

### D11 [SHOULD_FIX] **[RECURRING]** — A second state generation can inherit the previous generation's managed root
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The managed-root key treats createdAt as a unique generation identifier. The state writer generates it with seconds precision. Two initializations of the same worktree and branch within one second can produce identical keys and marker identities, so a replacement state can adopt the old root and its contents.
- **Disposition Note**: A random buildRootId in the state replaces the identity digest. A new generation cannot compute an earlier root (3.3).
- **Codified**: `I-13` | guard=`StateGenerationTests: init --force and reset with a fixed clock never reach the earlier managed root`

### D12 [SHOULD_FIX] **[RECURRING]** — The receipt row limit can make a valid ownership manifest impossible to settle
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — With 4,097 disjoint retained caches outside the managed root and no filesystem observations returned before the deadline, the specified count cannot exceed 4,096. A bounded receipt leaves at least one path uncovered, so the remaining scan_incomplete finding forces another correction. The named zero-result test contradicts the capacity rule.
- **Rounds Seen**: 1, 2, 3, 4, 5, 6
- **Pattern**: The registry accepts an unbounded number of distinct build-output rows, while a new receipt can contain at most 256 entries. With 257 registered caches that need individual dispositions, a receipt fails either the shape check or reconciliation. A correction attempt cannot change that outcome, and imposing the cap on future writes would leave valid existing manifests unsupported.
- **Disposition Note**: The count covers every path that is not verified to be absent (5.3).
- **Codified**: `I-16` | guard=`SettlementTests: 4097 retained caches outside the managed root and a scan without any result settle as unverified for both receipt writers`

### D13 [SHOULD_FIX] **[RECURRING]** — Elapsed-time checks cannot enforce the specified scan deadline
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Entry counts and elapsed-time checks bound a traversal only when each filesystem operation returns. Discovery reads, directory iteration, lstat, and metadata reads can block before the next deadline check, including on the current volume. The design explicitly accepts this overrun, which leaves no way for the requested CLI to return a marked partial result within its time limit.
- **Disposition Note**: Discovery and measuring run in a supervised child process. The parent returns at the deadline without waiting for it (5.3, 6).
- **Codified**: `I-8` | guard=`ScanTests: a blocked file operation returns within the limit and is marked as partial`

### D14 [SHOULD_FIX] **[RECURRING]** — Full binary rollback leaves persisted receipts unreadable
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Finishing an unsettled receipt moves it into the historical set with its new keys intact. Reverting the receipt validator still makes that sidecar unreadable to old consumers. Rewriting historical receipts in place would also change receipt identity and cross the existing immutability boundary. The stated full rollback has no path that preserves both readable history and receipt identity.
- **Disposition Note**: Step 1 is the supported rollback target. The downgrade command is removed, because settled receipts are never rewritten (8).
- **Codified**: `I-9` | guard=`RollbackTests: the code of step 1 reads a settled receipt with all new fields`

### D15 [SHOULD_FIX] **[RECURRING]** — The hook has no rule for deriving platform and role from a command
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — For two pre-existing free-form directories used by xcodebuild with the same explicit SDK, the first observed row has a key but no class. It cannot win the pin lookup. The next call can only point to a managed-root fallback or omit the duplicate warning, leaving R2.5 unsatisfied for this common path.
- **Rounds Seen**: 1, 2
- **Pattern**: The missing-flag warning must name the pinned <platform>__<role> directory, and the duplicate warning compares directories by platform and role. The detection table assigns only kind and class to an observed output. No section says how platform and role are derived from the command, what happens when they are unknown, or which registered row counts as the pin. Hook rows for free-form paths therefore have no key to compare, and the hook cannot compute the directory it has to name.
- **Disposition Note**: The registered directory of a key is the earliest active row that is not evidence, independent of class and deletion (3.3).
- **Codified**: `I-17` | guard=`HookWarningTests: two existing free-form folders with one key, the second warning names the first`

### D16 [SHOULD_FIX] **[RECURRING]** — Settlement has no result for a computed managed root that exists without a valid marker
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The settlement scan covers only a proven root, and proof needs the marker. The design accepts that marker creation and registration by the hook can both fail, and it never adopts a non-empty root without a marker. A build that used the pinned path after such a failure leaves an unregistered cache in exactly the root computed for this task. No finding code and no buildOutputCheck status covers this case, so an empty registry can settle as verified although the root was never scanned.
- **Disposition Note**: New finding root_unproven, verified requires a proven or absent root (I-8), and build-root --renew continues without adoption (3.3, 5.2).
- **Codified**: `I-8` | guard=`SettlementTests: a computed managed root without a valid marker gives root_unproven and is never scanned`

### D17 [SHOULD_FIX] **[RECURRING]** — The audit does not classify tasks that were cleaned without a group settlement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Exact equality fixes the earlier ordering bug, but a fresh linked worktree at the same path can have no prior state or archive to consult. If its clock yields the old creation second, standalone cleanup can bring it to cleaned-up and the old group intent will incorrectly classify it as settled. The supported reader-only rollback can also write a replacement using the old second-resolution init behavior.
- **Rounds Seen**: 1, 2, 3, 4, 5, 6
- **Pattern**: The audit derives settlement only from a settled cleanup intent in a group record. Standalone, legacy and directly retired tasks finish their cleanup without such an intent. The design says that the stage cleaned-up alone does not prove settlement, but it assigns no category to these tasks. An implementation can drop them, leave them without an explanation, or list them as waiting for manual QA for as long as the worktree exists.
- **Disposition Note**: init writes a random ID into each state, and the audit compares only this ID. The rule for increasing timestamps is removed (3.2, 3.3, 5.3, 6).
- **Codified**: `I-18` | guard=`AuditTests: one test per line of the category table, a replacement with the same createdAt in the same and in a recreated worktree, a replacement written by the step 1 code`

### D18 [SHOULD_FIX] **[RECURRING]** — Live multi-harness verification of non-blocking PreToolUse warning channels and scratch-dir sandbox writes
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The contract for non-blocking PreToolUse warnings (hookSpecificOutput.additionalContext without decision/permissionDecision on Claude and Codex; '{}' on Antigravity) and managed root placement under ~/.t3/scratch/build/v1 is settled in design, but Codex is known to report unsupported hook JSON fields as failed runs and sandboxed harness write access to ~/.t3/scratch is unverified on live local binaries.
- **Disposition Note**: Record probe results in the implementation verification log and keep format_hook_response unit tests asserting exit code 0 and zero decision/permissionDecision keys for every harness.

### D19 [SHOULD_FIX] **[RECURRING]** — A single HOME expansion rule changes the meaning of literal output arguments
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new rule handles direct quoted HOME arguments but still accepts an apparently literal nested segment whose argument depends on outer shell expansion. The observer can write a row for a different path from the one the build receives.
- **Rounds Seen**: 4, 5, 6, 7
- **Pattern**: The observer treats token text as shell syntax in execution modes where it is already a literal argument. The shell classifier also strips quoting before returning tokens.
- **Disposition Note**: A value must be literal in every enclosing shell layer, judged on the raw text before quotes are removed. Otherwise nothing is registered (4.1 item 7).
- **Codified**: `I-19` | guard=`HookPathTests: fixture command records the received path for each quoting form and for nested shell text, through the hook and run --command`

## Implementation checks

- [ ] D18 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-test-gate.py hook --harness <claude|codex|antigravity> and live Claude/Codex/Antigravity PreToolUse invocation","expected":"Exit code is 0 with no decision/permissionDecision field; each enabled harness accepts the warning payload without marking the hook failed; Antigravity stdout remains '{}'; and ~/.t3/scratch/build/v1 marker creation either succeeds or fails open without blocking the command.","invariant":"Allowed PreToolUse warnings never emit decision or permissionDecision, exit 0, do not trigger hook failure reports on enabled harnesses, and managed-root creation under ~/.t3/scratch/build/v1 succeeds or degrades gracefully under sandboxed execution.","scenario":"Execute an allowed xcodebuild command without -derivedDataPath and an allowed xcodebuild command targeting ~/.t3/scratch/build/v1/... in a managed worktree on each installed harness."}
