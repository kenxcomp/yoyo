# Heavy-build deferral and safe stale-run cancellation

The pinned PRD remains the authority for the locked decisions, non-goals and remaining assumptions. Keep it verbatim in the committed plan. This design covers governed host classification and managed-run lifecycle in `plugins/t3-workflow`, with a Stage 3 protocol ordering update. It leaves WIP accounting, CR severity rules and external build locks outside the implementation.

## Invariants

- **I-1.** Existing admission rank is the floor. Heavy recognition raises it to at least `task-full`. A matching trusted `allowCommands` entry stays the policy escape hatch for every role, as today. Child delegates get no other way to run a heavy build.
- **I-2.** Admission cost and test evidence are independent. A pure heavy build consumes an authorized run and writes build evidence only. It can satisfy a build failure of exactly the same command. It never proves that tests ran and never satisfies a failure that was recorded as something else, also after a policy change.
- **I-3.** `testGate` owns run identity, leases, cancellation and evidence, and every transition is one CAS. The order of the committed CAS writes decides each race. A late writer can affect only its own run and the lease under which that run was claimed.
- **I-4.** Each signal needs a fresh ownership proof. The runner proves ownership by holding its own child that it has not reaped. Every other process proves it by a recorded start identity. Without a proof there is no signal, and the record stays.
- **I-5.** A pause belongs to one report, identified by its receipt slot or, for an ungrouped task, by its claim file. It has an effect only after that report is validated and, for a grouped task, stored, and it covers only leases and runs from before the report. The one exception is a storage failure, described under "Report without a pause". The open pause is stored in `testGate` until its work is done, so any later step can finish it. The wake, the canonical event, stdout and the exit status of the report do not change.
- **I-6.** If settlement commits before the cancellation intent, the real result stays. If the intent commits first, the run is cancelled whatever its exit code is, exits nonzero, and leaves neither a test result nor a failure diagnosis.
- **I-7.** No payload runs before its group is recorded, and an identity is recorded only for a child of the recording process. A held PGID without a recorded identity is never proven gone in the same boot. Every retained `activeRun` has a documented exit that sends no signal once its processes are proven gone.
- **I-8.** An operation requests the cancellation of an older run only after each of its other conditions holds.

## Classification and admission

Put Xcode recognition and heavy policy matching in `policy/heavy_build.py`. Retain the public four-element segment classification and the existing suite-key representation. Use one internal decision for hook, `check`, `run`, target-command unlock, manual failure capture and invocation-error correction. It carries the prior tier, admission tier, heavy reason and evidence kind. Derive those from the same parsed invocation, including for direct argv execution.

1. Preserve tamper checks and the existing shell segment expansion. Recognize the trusted managed CLI in its actual script position so new patterns do not match its payload as if it were a raw outer command. The inner command is independently evaluated by `run`.
2. Compute the existing policy and test rank. Determine the heavy reason independently in the order `releaseBuildPatterns`, `heavyBuildPatterns`, then built-in Xcode recognition. Apply the heavy floor even when a focused pattern or custom runner matches. Keep `repo-wide` authorization when it applies. A trusted `allowCommands` match is allowed for host and child as today, and the heavy and evidence facts stay available internally. Without such a match, enforce the child restriction before the focused and non-test allow branch.
3. Reuse the execution-aware wrapper peeler on the segment's original tokens for recognition, and keep the existing canonical tokens, cwd, environment overrides and actual execution argv. Preserve compound-command handling and the single-direct-invocation constraint for managed runs. A compound command containing a heavy segment is deferred, and each eligible invocation can be run individually through the managed CLI.
4. Add optional regex arrays to the existing defaults, loader, merge and schema. Use the current 64-expression and 512-character per-expression limits, regex compilation and raw plus normalized matching. Both arrays enforce the same floor. The release list describes release and distribution work, and the heavy list describes cost irrespective of configuration. Keep user defaults, the pinned project layer and user project overrides in their existing append order. Explicit validation reports an invalid layer. Governed loading continues to use the base-pinned policy.

Use an argument table for actions, option operands, query flags and build-setting assignments. Consume known option operands before recognizing actions or flags. For example, `-scheme archive` and an operand containing `Release` do not establish a heavy action. Recognize Xcode actions and flags case-insensitively for admission, without rewriting the executed arguments. Recognize separate and equals-style configuration selection and explicit `CONFIGURATION=` assignments. Treat any explicit release-like selection as heavy when multiple values are provided. Verify accepted Xcode spellings during implementation and keep classifier coverage portable.

| Form | Decision and reason |
| --- | --- |
| `archive` in any real action position and `-exportArchive` | Apply the heavy floor. Archive and archive export are packaging work. |
| `build`, `build-for-testing`, `analyze`, `docbuild`, `install`, implicit build, `test` or `test-without-building` with explicit Release | Apply the heavy floor. For genuine tests, keep the test evidence scope and stronger admission requirements. |
| `Release-Prod`, `Release_AdHoc`, `App Release`, `App.Release` | Apply the Release rule. `release` is a complete component separated by whitespace, `.`, `_` or `-`. |
| `Prerelease`, `ReleaseCandidate`, `AppStore`, `Distribution`, `Production`, `Profile`, `Beta` or `Staging` | Use existing classification unless a policy pattern matches. These labels can carry project-specific meaning. |
| Debug/default `build`, `build-for-testing`, `analyze`, `docbuild`, `install` | Use the existing tier unless a policy pattern matches. An action name alone does not indicate release intent for these commands. |
| `clean` or `installsrc` alone, genuine information queries, dependency resolution or dry run alone | Preserve the current tier. When multiple real actions are present, the strongest action governs. A query flag appearing as an option operand has no effect. |
| Other tools and compiler settings without an explicit release configuration | Keep the existing result unless policy matches. This includes `swift build` and unconfigured `cargo build --release`. |

Use build-specific wording with the existing block codes. The host message identifies the deferred command and gives `unlock-final` followed by `run -- …`, the existing `grant-override --reason …`, or a trusted policy exemption as applicable. The child message directs the work to the host. Preserve build-output observation and keep it independent of admission.

## Evidence and recovery

`policy/build_evidence.py` owns the optional list `testGate.buildRuns`. An entry has the shape of a `verifiedFullRuns` entry plus the heavy reason `xcode`, `heavy-pattern` or `release-pattern`, with the admission tier as its tier. The reason explains the admission and has no part in recovery. A successful pure heavy build is written there and nowhere else. A Release test uses the existing test evidence, with the promoted tier for admission and lease consumption. A command is a test when it has an explicit test action or matches a configured test runner. A tier pattern alone does not make an opaque heavy command a test.

- **Test readers are safe by default.** `verify-final-gate --require-verified`, the completion check and the evidence projection continue to read `verifiedFullRuns` for the presence of tests. No reader has to learn an exclusion. An older reader does not see build passes and fails closed.
- **Failures keep their present shape.** A failed heavy build writes the ordinary diagnosis with its suite key and admission tier, and blocks completion and CR until it is resolved.
- **Obligations.** Both resolvers, `resolve_unsatisfied_obligations` and its mirror in `t3-cr-state.sh`, take their passes from `verifiedFullRuns` and `buildRuns`. The suite key and the tier, revision and time rules stay as they are. The suite key does not contain the policy, so the recorded kind of the failure decides which passes count:

  | Recorded `evidenceKind` of the failure | Passes that can satisfy it |
  | --- | --- |
  | `build` | `buildRuns` and `verifiedFullRuns` |
  | `verification` (each new failure that is not a pure heavy build), or none (older version) | `verifiedFullRuns` |

  An old failure has no stored fact that proves its kind. Its tier does not, because a trusted `allowCommands` entry gives a test runner the tier `non-test`. So no reader infers a kind from the tier, the command or the current policy. An old failure of a heavy build therefore stays open on its HEAD after the upgrade, and a new HEAD resolves it. The upgrade order avoids this case.

  Failures are merged by suite key and table row, not by suite key alone. Within one row the present merge rules apply. So a verification failure that its own pass has settled stays settled when the same command later fails and passes as a build. A correction chain keeps the row of its source. An obligation is open if any of its rows is open. Both resolvers, and the exception that deduplication makes for open obligations, use this one decision. No diagnosis is rewritten, moved or archived. A code defect still needs a new HEAD.
- **Corrections.** Each new diagnosis records its `evidenceKind`, and `failureHistory` keeps it. `record-failure-cause --corrected-command` requires that source and target are both pure heavy builds or both not. A build can therefore correct a malformed build and can never correct a failed test. Within one kind, the present tier, cycle and order checks apply to the admission tiers. A source without the key is never a build, also with `--original-command` or `--reclassify-legacy`.
- **Deduplication** of a build needs the exact suite key in `buildRuns`. The shortcut that accepts any repo-wide pass reads only `verifiedFullRuns`, so neither kind blocks the other. This holds at check, claim and `unlock-final --allow-repo-wide`. A repo-wide unlock with `--target-command` applies the rule of the kind of its target. An unlock without a target keeps the present shortcut, and its refusal names `--target-command` as the way to a different build. An explicit override can repeat a build.

Show `buildRuns` and `cancelledRuns` in `status` and in the evidence projection. Keep pure builds out of the test-run metrics. Preserve the behavior of non-heavy `--final-check` runs.

## Managed startup and verified termination

`test_gate.py` gets thin wiring only. `policy/process_identity.py` owns platform observations, the ownership proof and the one verified group signal. `policy/stale_run.py` owns the intent, escalation, closing, the pause fence and the lease rules. Each new production module stays within 500 lines.

**Startup.** The managed command remains the leader of its own session and process group. No helper process stays beside it, so `timeout` and `gtimeout` wrappers keep their group and exit behavior.

1. `claim_active_run` records the runner with its start identity. A caller can pass an existing PGID. Its identity is recorded only if its leader is a living child of the caller, with PID, PGID and session equal and different from those of the caller. For every other PGID no identity is recorded, so no process ever signals that group.
2. The runner spawns a short launcher as session and group leader. It waits on a private pipe and has executed nothing of the command.
3. The runner attaches the PGID and the start identity of the launcher in one CAS.
4. The runner sends argv and environment through the pipe. The launcher restores the default signal dispositions and replaces itself with the command by `exec`. PID, PGID and start identity stay the same.

End of file on the pipe ends the launcher. So the death of the runner before step 4 starts nothing. An `exec` error returns through a second pipe that closes on success, and maps to the present spawn-error kinds and exit codes.

| Attach result | Runner action |
| --- | --- |
| Recorded | Start the command. |
| Identity unavailable on this platform or unreadable | Attach the PGID without an identity and start the command. No other process ever signals this run. |
| `activeRun` is no longer this run, or CAS retries exhausted | Close the pipe. The run is "not started": clear only the matching `activeRun`, keep the lease and its count, write no diagnosis and no evidence, and exit nonzero with a retry message. |

A record of the new format without a PGID therefore proves that no payload ran, and it is dead as soon as its runner is gone. A refused claim starts nothing, keeps the lease and writes no diagnosis, as today.

**Identity.** A start identity is one opaque string. On macOS it is `darwin-bsdinfo:<seconds>.<microseconds>`, read with `proc_pidinfo(PROC_PIDTBSDINFO)` from libSystem through `ctypes`. On Linux it is `linux-proc:<boot ID>:<start ticks>`, read from `/proc`. Own processes can be read without privileges. A failed read means no identity. Sessions come from `os.getsid`, because `ps` on macOS has no session column. A `ps` snapshot supplies parents and group membership for all users. A proof by another process requires all of these: PID and PGID above one, a leader whose PID equals the PGID, own UID, equal start identity, a complete snapshot, and a group that contains neither the caller, its group and session, nor any ancestor of the caller. After the leader has ended, the proof continues only through a member that an earlier proof of this cancellation recorded and that is still in the group with the same start identity. A group ID cannot be reused while a member remains. The runner PID is never signalled by another process, because its group belongs to the shell of the agent.

One observation has three results:

- **owned-live**: the proof holds.
- **proven-gone**: every recorded ID is absent, or a process with another start identity holds it. Without a recorded identity there are two rules only. A runner PID held by a process that started in a later second than `startedAt` is another process, because the runner exists before its claim. A system boot after `startedAt` proves that all recorded processes are gone. A held PGID without identity is otherwise `unknown`, because the genuine leader also starts after `startedAt`.
- **unknown**: everything else, including living members without a leader and without a recorded member.

Automatic triggers signal only `owned-live`. They treat a record whose IDs are all absent as dead, as today. They retain a record with a reused ID and name `abort-run` in the refusal. Plain `abort-run` clears every `proven-gone` record without a signal and refuses the other two. `abort-run --kill` also ends an `owned-live` run through the same cancellation. For `unknown` it refuses and prints the IDs and the way to inspect them. After the user ends those processes, plain `abort-run` clears the record.

**Cancellation.** The intent `activeRun.cancel` holds an operation ID, reason, time, the `issuedRevision` of the lease that it may drop, and up to 64 verified members. It is the single point that orders the race:

1. Observe. A leader that has ended while its runner lives means that the real settlement is near. Wait for it within the budget and write no intent. A run without a PGID and with a live runner is still starting and gets the same bounded wait for the attachment.
2. For `owned-live`, commit the intent by CAS. If the run has settled in the meantime, the real result stays and there is nothing to cancel.
3. Prove ownership again and send `SIGTERM` to the group. Allow two seconds and refresh the member list while a proof holds.
4. Prove ownership again and send `SIGKILL`. Allow one second.
5. Close the run when the group is empty. A zombie does not count as a member.

An executor that dies after step 2 needs no reconstruction of whether its signal was sent, because the outcome was fixed when the intent was committed. A command that ends by itself between the last observation and the intent is also recorded as cancelled. This can lose a result, which costs one repeated run. It can never create a pass, a failure or a diagnosis. A second canceller adopts the existing intent. The total has one monotonic limit of six seconds. The remaining time is passed to each state read, lock wait (`T3_WF_LOCK_WAIT_MS`), subprocess and CAS retry. If it expires, the intent stays and the next trigger or `abort-run --kill` continues. The gap between proof and signal is the POSIX minimum and is documented. Processes that left the group are outside the authority of this feature.

**Settlement and closing.** Without an intent, the runner settles on the exit status of the command and returns within the present output limit, even if descendants remain in the group. With an intent, the runner does not record a result. It waits at most six seconds for the group to become empty and for the run to be closed. The runner and the canceller use one idempotent close function: it requires an empty group, clears `activeRun`, applies the lease rule and writes one record per run ID. If members survive, the record and its intent stay. The runner then prints `[T3_TEST_GATE_CANCELLED]`, exits nonzero and emits no failure or quality event. `testGate.cancelledRuns` keeps the last 20 records with run, HEAD, tree, reason, outcome and time. A runner that finds neither its run nor its record exits nonzero, says that the run was cleared and writes nothing.

An external `SIGINT` or `SIGTERM` to the runner is forwarded to its unreaped child group as today and, without an intent, keeps the ordinary failure behavior. The forwarder stays a direct `killpg` without subprocess calls, so it is safe in a signal handler, and it sends nothing once the child is reaped.

## Trigger wiring and lease rules

**Pause.** `t3-flow.py result` with a `decision.required` event opens a pause in `testGate`, outside all flow locks. The object `testGate.pause` is both the admission fence and the durable record of the open work.

A grouped report is identified by the slot in which the publishers already store it. One read-only helper beside them in `communication/continuation.py` answers whether the slot is free, and one answers whether it holds a `decision.required` event. No other code restates these rules. An ungrouped report has no stored receipt, so its single right to open a pause is a claim file:

| Report | A pause can open if the request is the current one and |
| --- | --- |
| Grouped, normal | the flow record has no event, and no active normal result is stored for the request |
| Grouped, `--human-direct` | no continuation receipt is stored for this request and `--op-key`. A normal result or another `--op-key` does not matter |
| Ungrouped | the flow record has no event, and this process has created the claim file of the request |

1. **Prepare (grouped).** The process reads the `testGate` revision first. Then it checks the Worker thread and worktree as `worker()` does, and that the slot is free. Then it writes `testGate.pause` in the state `prepared` by a CAS on exactly that revision. After a conflict it repeats all three steps. The object holds the slot, the identity of the reporting process and this fence revision. An archived request, `--receipt-id` and an occupied slot open no pause. No process, grouped or ungrouped, replaces the pause of another living process. It waits for it within the limit below. A pause that a dead process left is finished first, within the six seconds of a cancellation. If it cannot be finished, it stays and the report is published without its own pause, as described below. While a pause has a living holder, claim, `unlock-final` and `grant-override` refuse with a retry message, so no lease and no run can appear until the report ends.
2. **Report.** The normal flow validates and publishes. After the receipt of a grouped report is stored, one CAS sets the state `actionable`. An ungrouped report opens its pause here, as described next. Then the wake is sent and the report is printed. Receipt, event, digest, wake and stdout are unchanged and carry no binding.
3. **Finish.** The reporting process calls `finish_pause` for its own pause. The function revokes a covered lease by CAS. From then on no run can start without a new unlock. The cancellation steps above follow for a covered run, so an unverified run gets neither an intent nor a signal. The CAS that leaves neither a covered lease nor a covered run removes the pause. A refusal goes to stderr in one line and does not change the exit status.

**Ungrouped order.** The process reads the `testGate` revision. The normal flow validates the report under its lock and releases the lock. The process then creates the claim file, writes the pause directly in the state `actionable`, prints the report and finishes the pause. The claim file is an empty file `t3-pause-claims/<SHA-256 of the request ID>` in the Git directory of the worktree, created with `O_CREAT | O_EXCL`. Three rules make it the one authoritative outcome of the request:

- Exactly one process can create it. Every other report of the request, concurrent or later, opens no pause, whatever the winner does afterwards. A report that fails validation creates no file, so its corrected repetition can still open the pause.
- The fence revision is the one that was read before validation. A CAS conflict repeats only the write and never reads a new fence revision. Another report of the request can be published without a pause only after the file exists, so nothing that is issued after its publication is covered. A lease that is issued between the read and the write survives.
- The file is never replaced or removed, and each request has its own. A delayed process of an earlier request can therefore change nothing for a later one, and its low fence revision covers no later lease.

**Report without a pause.** A report whose fence cannot be written within one second, or whose predecessor cannot be finished within its limit, is published without a pause. Nothing is cancelled automatically, and stderr names `abort-run --kill`. The report has then given up automatic cancellation for good: its receipt or its claim file already exists, so no repetition takes a new fence. If the claim file cannot be created for another reason than its existence, for example on a full or read-only disk, the report is also published unchanged and without a pause, because a pause report must never be prevented. No store can then record that the right is used up. A repetition after the disk has recovered and before the consumption can therefore open a pause and end a managed run of this same worktree that was started in between. This costs one repeated run and one unlock. It is the only exception to the coverage rule of I-5, needs both a storage failure and a repeated report, and is documented as a limit.

If the report fails, the process removes its pause and nothing is cancelled. If the process dies, the state decides. An `actionable` pause is finished. An ungrouped process that dies between its claim file and its pause cancels nothing. A `prepared` pause is finished only if its slot now holds a `decision.required` event, and is otherwise removed without effect.

A new lease records the `testGate.revision` of its own issue in the immutable key `issuedRevision`, and a run copies it from its lease. A lease or run is covered if this value is not above the fence revision. A lease or run without the key comes from an older version, so it is older than every fence and is also covered. Later revision changes, for example from the blocked counter, have no influence, because only the two recorded values are compared. Whatever a resumed task unlocks has a higher value and is not covered.

**Recovery of a pause.** `finish_pause` starts from the state of the worktree, not from a consumed receipt, a request status or a convergence marker. It does nothing when there is no pause, or when another process holds it and lives. These callers run it after their locks are released, also when their own operation was a duplicate:

- `consume`, group reconcile and resume-convergence, with the worktree of the flow record. A failure is reported and does not undo their commit. Previews do not call it.
- A repeated `result`. Its receipt or claim file exists, so it opens no pause and can only finish an open one at the original fence revision.
- The next claim, unlock or override, before it is evaluated. This is the final guarantee for grouped and ungrouped tasks: a resumed task cannot start a run before the old one is handled.

Other events do not touch the pause object or the claim files.

**Newer state.** `unlock_final`, `grant_override` and `claim_active_run` share one two-phase admission. All existing conditions are checked first. If the only remaining obstacle is a live run of another HEAD or tree, the operation leaves its CAS callback, cancels that run and evaluates everything again once against fresh state before it issues or consumes a lease. The same HEAD and tree refuse at unlock and claim as today, and `grant_override` keeps ignoring such a run. A new commit with an identical tree is a newer state.

**Stage 3.** `verify-final-gate` gets the option `--allow-superseded-run`. With it, a run whose recorded HEAD is not the current one is reported and does not block, and all other checks still decide the result. The option cannot be combined with `--require-verified`. Only two callers use it: the first evaluation in `unlock-final --purpose stage3-final`, and the pre-gate check in step 8 of the review protocol. `unlock-final` therefore proves the clean tree, base, convergence, reviewed range, the absence of a pending diagnosis or code defect, and the visual gate before it cancels anything. An outstanding rerun of a diagnosed failure does not refuse here, because the new lease is the way to discharge it. As today, only the call with `--require-verified` after the suite demands it. The second evaluation in `unlock-final` runs without either option, as today, before it issues the lease. All other calls, including those before a push or merge, block on any active run as today.

**Leases**

| Event | Lease |
| --- | --- |
| Newer state, and natural settlement | The run changes only the lease with its own `issuedRevision`. If both lack the key, the HEAD is compared as today. A run without the key never changes a lease that has one. |
| Pause | Dropped if covered, also when no run was live. The resumed task unlocks again. |
| `abort-run` | The lease that exists when the abort is authorized is dropped. A lease that is issued while the group ends stays. |

## Compatibility, rollout and rollback

Synchronize the closed Perl validator and both JSON schemas. All new keys are optional and written only when they carry information:

| Key in `testGate` | Content | Lifetime |
| --- | --- | --- |
| `buildRuns[]` | Pass entry plus `reason` | Like `verifiedFullRuns` |
| `cancelledRuns[]` | `runId`, `headSha`, `treeHash`, `commandSummary`, `reason`, `outcome`, `requestedAt`, `endedAt` | Last 20, unique by `runId` |
| `pause` | `state` (`prepared` or `actionable`), `request`, `slot` (report kind and receipt name), `holderPid`, `holderStart`, `revision` (the one that was read before the freshness check or the validation) | One object, removed when its work is done |
| `lease.issuedRevision` | Integer | Like the lease |
| `activeRun.issuedRevision`, `runnerStart`, `groupStart` | Integer and two start identities | Like the run |
| `pendingFailureDiagnosis.evidenceKind`, `failureHistory[].evidenceKind` | `build` or `verification` | Like the diagnosis |
| `activeRun.cancel` | `operationId`, `reason`, `requestedAt`, `leaseRevision`, `members[]` with `pid` and `start` | From the intent to the close |

`reason` is `newer-state`, `decision-required` or `operator-abort`. `outcome` is `terminated`, `killed` or `ended`. No key needs an acknowledgement, and no history size refuses a run. A claim file is empty and is written only for a validated `decision.required` report of an ungrouped task. Older versions ignore it.

States and policies from before this feature load unchanged. An `activeRun` of an older version has no identity and is never signalled. Update the installer manifest and its tests, the isolation classifications, `references/test-scope.md`, the bilingual plugin READMEs, and the affected skill, stage and review protocol references. Keep the input documents of the replay benchmark unchanged.

`t3-workflow` and `t3-cr-loop` ship in one release and are upgraded together. An older policy loader drops a whole layer that has one of the new pattern keys, so every install is updated before such a key reaches a shared base. An older executable must not work on a worktree with new-format runs, because the old `abort-run --kill` sends its signals before the state helper can refuse the new keys. The upgrade order is therefore fixed and documented in `references/test-scope.md`:

1. Let the managed runs of all worktrees end, or end them with the old version. Rerun a diagnosed failure that still needs a pass on its HEAD.
2. Install both plugins for every harness on the machine. Check each target with `install-skills.sh --check` and compare the installed test-gate hooks with the new script path.
3. Restart sessions that still use the old skill or hook path. Then start new runs or publish a new policy key.

An older state helper refuses a state with one of the new keys. It names the key, loses no data and leaves the file unchanged.

Rollback removes behavior and keeps the format. A release that withdraws the feature disables classification or triggers. It still accepts the optional keys and keeps the verified `abort-run`, the completion of an existing intent and `finish_pause`. Returning to a plugin version from before the feature is not supported while a task state has these keys, which is the documented precedent of `buildRootId` in `references/build-outputs.md` section 7. Finish or retire such tasks first. No conversion command is added. The pause hook, the newer-state admission and the heavy classification are separate commits, so each can be withdrawn alone.

## Acceptance and implementation order

| Criterion | Required evidence |
| --- | --- |
| AC-1 | Real hook, `check` and `run` with a stub Xcode executable. Exercise archive, Release, option operands, wrapper and compound forms, a trusted exemption that gives host and child the same result as before, child refusal without one, one lease use, same-HEAD deduplication and override. Prove a build-only pass fails real CR `--require-verified` and a genuine test passes it. A failed archive is satisfied by a later pass of the same command in both resolvers, adds no `verifiedFullRuns` entry and leaves a failed test open. A malformed archive is corrected by an archive, and a failed test refuses a build as its correction. A heavy build that is `repo-wide` by policy does not block a different repo-wide test on the same HEAD, and the reverse holds through a targeted unlock. A configured test runner that failed, and that a changed user policy then classifies as a heavy build, stays open in both resolvers after a build pass and an unrelated test pass. The sequence verification failure, verification pass, build failure, build pass leaves nothing open. An old failure stays open after a build pass at every recorded tier, and refuses a build as its correction. The fixtures include a test runner that an `allowCommands` entry gave the tier `non-test` before a policy change made it a heavy build. A new HEAD resolves each of them. Both resolvers read the same fixtures, with an unrelated test pass present. |
| AC-2 | Real hook coverage for Debug/default, query, `swift build` and unconfigured `cargo build --release`. Classifier fixtures include legacy higher tiers, explicit test actions and configuration ambiguity. |
| AC-3 | Pinned project and user-default/project arrays append, malformed values get the existing validation behavior, a mutable checkout cannot override pinned policy, and legacy policy retains its unaffected classifications. |
| AC-4 | Real managed parent and descendants with grouped normal, human-direct and ungrouped pause reports. Compare canonical event, digest, wake and stdout, assert group exit and lease revocation, and verify replay after resume leaves the replacement run intact. Verify an unused lease is revoked and other events leave the run alone. Interleave unlock, override and claim with the fence, publication and finish. Revoke a legacy lease after the blocked counter has changed the revision. Kill the Worker after publication, and the consumer after its commit and after convergence cleanup. Finish through a duplicate `consume`, reconcile, resume-convergence and, for an ungrouped task, the next unlock, each once and without effect on a resumed lease. Replay a consumed report by request, `--op-key` and `--receipt-id` after the task has resumed and claimed a run: no pause opens and the run survives. A report that fails, a grouped Worker killed after the fence and before publication, and an ungrouped Worker killed between claim file and fence cancel nothing and leave the lease. An ungrouped report that fails validation and is then corrected opens its pause. A `--human-direct` pause with a new `--op-key` after a consumed normal result ends the run. An ungrouped report that is repeated opens no pause, before consumption with a replacement override and run, and after consumption. Two concurrent reports never replace the pause of a living holder. Hold the state lock during an ungrouped report, so that it is published without a pause. Then release the lock, grant an override, start a run and repeat the report before its consumption: no pause and no intent appear, and the run and its lease survive. Repeat this with a predecessor that cannot be finished. Suspend an ungrouped report after its revision read, after its claim file and after a CAS conflict, publish a second report, grant an override and resume the first: at most one pause exists, it keeps its first fence revision, and the new lease and run survive. Resume a delayed report of an earlier request after the next request has reported. Make the creation of the claim file fail: event, stdout and exit status are unchanged, and no pause opens. |
| AC-5 | Real commit A → running command → commit B → unlock → new managed run. Cover standard and documented Stage 3 paths, override, identical-tree new commits and same-state refusal. Verify a replacement lease survives, also an override on the original commit while the old run is being cancelled, aborted or settles by itself. A direct `stage3-final` unlock with a wrong base or without convergence leaves the old run and its lease untouched. A stale run plus a diagnosed recoverable failure on the requested HEAD admits the retry, and the strict call refuses until the retry has passed. |
| AC-6 | Real TERM-resistant child and descendants escalate to KILL within the operation deadline. Hold the workflow-state lock during a cancellation and prove the same limit. Include a real `timeout`-wrapped command whose payload and descendants must be gone before `activeRun` clears. Keep an unverifiable or surviving group recorded with an actionable refusal. |
| AC-7 | Assert zero destructive syscalls for reused PID/PGID, wrong start identity or UID, self, ancestor, same session, missing or legacy identity, unreadable snapshots and identity changes before escalation. Use an independent foreign process and prove it survives. Cover owned and unverified leaderless cases. A record with a reused PID stays on automatic triggers and is then cleared by plain `abort-run` while the foreign process survives. A direct claim with the PGID of a group that the caller did not start records no identity and leads to no signal. A legacy record with a dead runner and a living leader is refused by plain `abort-run`. |
| AC-8 | Kill the real runner before the attachment commits and exhaust the attachment retries: no payload executes, and the lease stays. Spawn errors keep their kinds and exit codes through the launcher. Deterministic interleavings at claim, every attach result, intent, natural completion, TERM, KILL and finalization. Cover a TERM handler exiting zero, executor death directly before and after TERM with the same cancelled outcome, settlement committed before the intent, late settlement after another cancellation, parallel cancellers and replacement admission. Retain real natural results and produce one terminal outcome without a spurious diagnosis for each cancelled run. A command that leaves a background child and exits zero returns promptly with its pass. |
| AC-9 | Confirm module sizes, schema parity, installer inventory and documentation. Load states from before the feature. Show that the validator of the baseline commit refuses the new keys by name and leaves the file unchanged. Show with an injected signal function that the baseline abort signals before that refusal, and that the documented installation check finds an old skill or hook path. |
| AC-10 | Run the applicable workflow, flow/group/reconciliation, gate, invocation-error, CR state, isolation, replay `verify-baseline` and temporary `install-skills.sh --check` suites on `FINAL_SHA`. Run real process integration on macOS and Linux without requiring Xcode. Preserve existing assertions. |
| AC-11 | Record per-ID Red-to-Green proof, passed Stage 2 calibration, converged high-risk Stage 3 review and PR head equal to `VERIFIED_SHA`. |

Freeze Red fixtures first. Then build in this order: state keys and schemas, heavy classification, build evidence with both resolvers, process identity, cancellation and settlement, newer-state admission with the Stage 3 condition, pause fence and recovery, documentation, and the complete check on the final SHA. Classification and build evidence are the first independent slice, with shared fixtures for both resolvers. Process identity, the launcher, the escalation and the deadline are the second, proven on real processes on macOS and Linux before a trigger is wired. The accepted Xcode spellings, the time budget and all implementation results remain to be demonstrated.
