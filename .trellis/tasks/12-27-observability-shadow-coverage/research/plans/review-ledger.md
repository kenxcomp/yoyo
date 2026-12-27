# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`
- **Effective PRD**: `4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full` (degraded)): verdict=`dirty`, design=`1caa9e3a435ad43d4007b581688cbb8c875bcd5ad0a2aec90b1d3b45462c933f`, prd=`4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`1bfa07951b6148d643ab9c9fd45f7233634b6bb6f4f53e0c344fe9e41e792949`, prd=`4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`869575ca4494b7f6546d06fbe884419ba8f29d7e8ca88e7d1a841c5173117d56`, prd=`4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`8baadaaadb97c2f4994545b74d8f0de5f7447405af4d6c0bfc3fd7dfa4d1c47d`, prd=`4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`6f01c2f2eb862595756e274ee5619bfb8ef3ecc81165744863d2da76fcf8df42`, prd=`4098f4c973e0737517992738bad2996f0e16014554978d0c81a7d7c2c9a1f2d1`

## Classes

### D1 [BLOCKER] — The cleanup signature cannot establish synthetic origin
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The fixture's scope labels and test outcomes are ordinary inputs to the production collector. A repository outside the current protection inputs can have the same hashed scope and a small history consisting of a failed test and an invocation-error diagnosis. Age, schema integrity and a successful fixture reproduction establish that the history is consistent with the fixture. They do not establish that the fixture created it.
- **Disposition Note**: Adopted with a smaller change than proposed. The design no longer claims proof of origin. It states that the signature is strong evidence, names the remaining case, and relies on the preview, --protect-repo, settings protection and explicit --apply. An independent provenance record cannot exist for stored rows, because the store keeps only digests (observability/quality.py:117-126). PRD R4.2 asks for a strict documented signature, and the two literals are used only in tests/test_invocation_error.py:60-61.

### D2 [BLOCKER] **[RECURRING]** — The cleanup protocol leaves writers without a guaranteed path to publication
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The new compatibility paragraph claims that an older clear cannot damage a record accepted by another request. The project, coordinator and task names can all match while their live directory is a new inode. The current-inode check proposed for upgraded commands cannot protect against the older clear.
- **Rounds Seen**: 1, 2, 3, 5
- **Pattern**: The live-inode check protects a writer after it acquires the project lock. There is also a contention interval before detachment, while cleanup holds the exclusive lock and persists the manifest. The design gives no outcome for a writer whose bounded attempts expire in that interval. The older-writer precondition is documented, but the command has no established way to prevent apply while a nonparticipating writer is active.
- **Disposition Note**: Mixed versions are no longer declared safe. Apply requires that no session and no standalone store command without the inode check still runs, and names clear, prune and reports. The store has no means to detect an old process, so the preview, help and reference state the prerequisite and the operator confirms it with --apply. Preview stays available without it. The one-rename protocol for current versions is unchanged.
- **Codified**: `I-6` | guard=`test_cleanup_keeps_concurrent_writers`

### D3 [BLOCKER] — Grouped Auto and shadow evaluation still runs before the fail-open boundary
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The proposed post-commit projection contains its own failures, but prepare still calls configure before the transaction commits. On Auto and shadow paths, configure evaluates optional evidence there and catches only ValueError and OSError. That evaluation also runs with collection disabled. A broader exception can fail prepare before the proposed exception boundary is reached.
- **Disposition Note**: Adopted. The pre-commit optional path only checks evidence for the existing assessmentStatus and contains every exception. The recommendation is built in the post-commit projection with collection enabled.

### D4 [SHOULD_FIX] **[RECURRING]** — The feedback predicate refuses tasks that were really delivered
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The disposition makes the operator authoritative for delivery while retaining verification that the task launched. The new fallback makes a prepared request sufficient for launch verification, including when the current flow record shows no bound Worker.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: [slot2] The coordinator is directed to ask after a verified merge, but the command accepts only a completed flow or a historical observation gate. A grouped legacy task can complete the actual merge reconciliation without going through flow consumption. In that case the repository already holds a task-bound merge command and a reconciled merge marker, while the proposed command still refuses the outcome. || [slot3] Eligibility needs a persisted task.completed transition in the flow record. The final-gate fallback is allowed only when the flow record is positively absent. Two kinds of delivered task fail this. First, the record holds only the current event. A human-direct continuation after delivery can publish blocked, failed or decision.required, and reconcile then overwrites rec['event']. The archived history entry does not store the old event. A post-delivery reopen or regression is exactly when this happens, and the record's presence also blocks the gate fallback. Second, local-direct-legacy and remote-legacy tasks never go through prepare or consume, so they have neither a flow record nor a gate row and can never use the command. R1 is limited to local-v2 launches, but R2 is not, and R2.2 requires a check that the task exists in the named scope.
- **Disposition Note**: start and command rows no longer verify a launch, because prepare writes them before a Worker is bound (t3-flow.py:482-493). Only result and gate rows from consume count, and an existing flow record without a bound Worker is not replaced by them. The acceptance test uses a real prepare without bind.
- **Codified**: `I-4` | guard=`test_group_feedback_after_legacy_merge`

### D5 [SHOULD_FIX] **[RECURRING]** — Delivery feedback coverage depends on an observed final gate and misses verified deliveries
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: [slot2] The verified command accepts a durable receipt even when there is no observed final gate. The report still defines delivered solely by that gate. A reconciled delivery, or a delivery completed while metrics were disabled, can accept verified feedback and increase the generic feedback count while remaining outside delivered_with_feedback. The same delivery with silence is also absent from the delivered-without-feedback population. || [slot3] The design treats reconciled completion as valid delivery for feedback, but reuses the observed final gate as the denominator for delivered tasks without feedback. Only the consume path writes a gate row. The reconcile path commits task.completed without any observation, so such a task can receive feedback and yet is never counted as a delivery with unknown feedback.
- **Disposition Note**: Adopted. Gate-based numbers keep their meaning. New counters show feedback without an observed gate, delivered tasks without feedback and all observed tasks without feedback, with a stated limit. No gate row is invented and no field is added to feedback rows, so older readers stay compatible.
- **Codified**: `I-4` | guard=`test_silence_stays_unknown`

### D6 [SHOULD_FIX] **[RECURRING]** — Marked policy events lack a shared cross-field validation contract
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Round 4 unified validation in quality.normalize() on the saved representation, closing raw-slot syntax gaps in JSONL replay, but Rules 1-4 still fail to reject reviewer_order_source='declared' with reviewers=[] when actual != 'direct'. | The prior disposition closes the malformed raw-slot path. It leaves a validly shaped empty array that contradicts the marked-event producer contract. It also leaves no evidence treatment for marked assessments whose version skips semantic validation. | The previous revision settled the representation and hashing path, but the enumerated rules still miss one cross-field condition stated in the same section. The marked event hides an unknown order in unknown_order and unknown_omissions, which are the counters this task is meant to make reliable. With a coordinator assessment that recommends Standard, slicing the empty list also gives empty omissions, so the row would enter the lower comparisons with a supposedly known order.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: The producer rules define complete and internally consistent marked events, while the stated boundary validates derived risk mainly by enum membership and recommended tier relative to actual. That permits a marked Critical event with medium risk or omission membership inconsistent with its recommendation. Direct JSONL replay is also a separate input boundary and currently bypasses saved-row validation.
- **Disposition Note**: Step-back assessment: simplify and implement to verify. One shared function defines the permitted reviewer order and the omissions for projection and validator. A declared empty order is valid only for Direct, and an unknown policy version is refused. A literal matrix test settles the remaining combinations.
- **Codified**: `I-2` | guard=`test_marked_policy_representations`

### D7 [SHOULD_FIX] **[RECURRING]** — The normal-suite guard cannot detect that an existing test file lost its isolation
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `new_evidence` — Class-level classification addresses the ledger's missing-setup case structurally. The newly specified runtime assertion assumes that the deleted method supplied isolation alone. The repository fixture and gate call show that this mutation cannot produce the requested sentinel write.
- **Rounds Seen**: 1, 4, 5
- **Pattern**: [slot3] R3.4 requires a guard test that fails if a test file loses its isolation and that proves the zero-write property with a run under a sentinel HOME with metrics on. In the design, the normal-suite guard runs only a synthetic unisolated sample and its isolated counterpart. That proves the detector works, not that repository tests are isolated. Real files are covered only by a discovery step that must 'demonstrate early isolation or reviewed non-writing behavior', and the design never says what is checked or how. The only check that runs real suites is an acceptance runner outside discovery, and no listed regression command invokes it. If someone later removes the isolation from test_invocation_error.py, the only measured writer, nothing in the regular suites is specified to fail. || [slot2] The planned negative smoke sample proves that a collector can write under a sentinel HOME. It does not exercise a regression in the structural guard itself. A suite can retain its approved fixture classification while adding an in-process workflow call before isolation or forwarding an environment snapshot taken before isolation.
- **Disposition Note**: Under I-5, require the guard to name the class for the deletion mutation. For the runtime negative control, assert both that the recorder entrypoint was reached and that an observation was created in the sentinel store.

### D8 [SHOULD_FIX] — The 30-day age condition makes phantom cleanup a no-op while the pollution still affects reports
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The signature requires all event times, file modification times and directory activity to be at least 30 days old, with no operator control. The task's own measurement found 282 fixture-signature directories, none older than 10 days. Overview and quality reports default to a 30-day window. A phantom directory therefore becomes removable only at about the time it leaves the default report that it distorts. The PRD asks only that a recently written directory is kept. It does not set 30 days, and the design gives no reason for that value.
- **Disposition Note**: Adopted. The fixed idle limit is 24 hours for automatic and named projects.

### D9 [SHOULD_FIX] — Cleanup removes the explicitly-named-directory path that the PRD defines
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The PRD protects known repositories and directories with start, gate, contribution, comparison and similar records 'unless the operator names that directory explicitly', and says a named directory still passes all path, ownership and lock checks. Locked Decision 3 has the same 'unless explicitly targeted' exception. The design makes --only-project a pure filter that still requires the automatic signature and all protections, and declares deletion of named directories outside the interface. This narrows a final requirement without escalation. It also leaves no supported way to remove the small phantom directories that the PRD observed with only contribution rows, one comparison row or one flow start.
- **Disposition Note**: Adopted. --project DIGEST waives only the content signature and known-repository protection for the named directory. All other checks and --apply stay.

### D10 [OPTIONAL] — policy_version=2 marks provenance that the new source fields already carry
- **Status**: `optional` | **Disposition**: `optional-noted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The design stamps grouped projections with policy_version=2 and also says that the explicit source fields, not the version, establish provenance. The evaluation rules do not change, because the design reuses routing.evaluate(). policy_version currently names the evaluator rules and is part of the report's comparison key. The bump would split identical-rule comparisons between grouped launches and existing or 't3-policy.py evaluate --record' events, while replay would still report policy_version 1.

### D11 [BLOCKER] **[RECURRING]** — Interrupted cleanup can delete records that arrived after the first scan
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: The first inventory exists only in memory. An ordinary publisher can append under the shared task lock after that inventory is taken. If cleanup detaches the project and crashes before rechecking it, a later apply cannot distinguish that concurrent append from the rows originally selected. Once the new row passes the idle limit, a named apply can delete it.
- **Disposition Note**: Superseded by the one-rename protocol of round 4. Nothing moves before the decision, so an interruption before the rename leaves the live task complete, including rows added after the scan. After the rename one later run finishes the .cleanup entry. The earlier restore-only recovery of a .check directory no longer exists.
- **Codified**: `I-6` | guard=`test_interrupted_cleanup_is_finished`

### D12 [BLOCKER] **[RECURRING]** — Restore-only recovery can leave two accepted originals for one event identity
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 3
- **Pattern**: Detachment temporarily removes the original from the create-only publication authority. A publisher can commit a different body for the same event key in the replacement project. The restore path then treats the occupied destination as an unplaceable record and leaves the true original outside normal reports indefinitely.
- **Disposition Note**: Removed at the root. Nothing is detached before the decision and nothing is put back, so a second original for one event identity cannot appear while the first one can still return. An interruption before the rename leaves the original in place and the existing replay and conflict rules apply. After the rename the history is deleted by decision of the operator.
- **Codified**: `I-6` | guard=`test_cleanup_keeps_concurrent_writers`

### D13 [SHOULD_FIX] — Interrupted cleanup after Step 4 rename permanently strands empty parent directories that a second run cannot finish
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: Step 4 renames the task directory to .cleanup/<inode>.<nonce>, discarding the vacated project and coordinator directory digests, and Step 5 removes .cleanup/<inode>.<nonce> before running rmdir on the coordinator and project directories. Any crash after Step 4, during file unlink, or before either rmdir leaves empty <project>/<coord> or <project> directories whose mtime was just updated to the current time by the rename or rmdir. A subsequent finishing --apply run cannot remove them: .cleanup recovery has no record of the vacated parents (and .cleanup is already empty if the crash occurred before rmdir(coord) or rmdir(project)); automatic scanning excludes empty scopes (design.md:109) and requires 24 hours of idleness (design.md:111); and --project DIGEST --apply executes rmdir only inside its per-task loop (design.md:118-122), which runs zero times when no task directories remain and also enforces the 24-hour idle window. This violates PRD R4.6 and makes the design's own AC8 crash-recovery test (design.md:136) impossible to satisfy. | Recovery knows the detached task inode and nonce. It has no durable link to the empty live coordinator and project directories. If apply stops after detaching the sole task and before removing its parents, another apply can finish deleting the quarantine, but the regular scan now sees an empty scope that fails selection. The same gap exists after the quarantine is removed and before either parent rmdir. | After the rename, cleanup deletes the task files and the .cleanup entry, and only then removes the coordinator and project directories. The only recovery state is .cleanup/<inode>.<nonce>, which does not name the original parents and may already be gone. A process that stops after the rename and before the last rmdir leaves an empty project tree. The automatic signature needs exactly one coordinator and one task and excludes empty scopes, so the next run keeps the tree. The named path does not define a project with zero tasks. The acceptance test for an interruption before each rmdir followed by a finishing run therefore has no specified mechanism that can pass.
- **Disposition Note**: The .cleanup entry carries both parent digests and is removed last, after the empty parents. A finishing run repeats the same step from the name alone. No manifest is added.

### D14 [SHOULD_FIX] — A legacy policy write can occupy the grouped prepare event key
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: The new projection shares initial-strategy with the existing manual evaluator and trusted import. Both accept caller-specified scope, and create-only publication preserves whichever row arrived first. An accepted initial prepare can therefore encounter a normal store conflict and leave an older unmarked comparison as the only policy event for the task.
- **Disposition Note**: The outcome is now defined. An explicit operator row that was written first stays the only policy row of the task, as the create-only store already decides (store.py:164-194), and counts as historical. A reserved second identity is not adopted, because readers treat two policy rows as ambiguous (insights.py:83-91) and AC5 allows no second event.

### D15 [OPTIONAL] — The two-second wait applies per event, while callers publish several events under one short deadline
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 4
- **Pattern**: The new wait is part of directory(), so every publication can wait up to two seconds. Several callers publish a batch into the same task directory from one process. The batch can then exceed the deadline of its caller, which kills the collector instead of receiving the documented false or busy result. A busy lock is rejected immediately today.
- **Disposition Note**: One two-second budget per automatic recorder process. Later events of the process get a single attempt.

## Implementation checks

- [ ] D6 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-quality.py import, and python3 -B plugins/t3-workflow/scripts/t3-policy.py replay with --file and with --repo","expected":"Import rejects the line, JSONL replay exits with an error, and the repository scan counts the saved row as malformed. No path counts it as a known order. The same event with actual direct is accepted.","invariant":"A marked policy event can declare an empty reviewer order only when its actual tier is direct.","scenario":"Submit an otherwise valid event with actual deep, reviewer_order_source declared, reviewers [] and omitted_reviewers [], once as derived and once with a coordinator assessment. Place the same body in the saved store for the repository replay."}
- [ ] D7 [SHOULD_FIX] {"entrypoint":"The normal workflow unittest discovery command from CLAUDE.md, focused on the isolation guard.","expected":"The guard rejects the regressed fixture and detects the sentinel write. The isolated control passes under both unset and forced-on metrics.","invariant":"The normal-suite guard detects loss of early isolation on an existing classified test entry point.","scenario":"In a disposable guard fixture, retain the approved setup call and move one real recorder subprocess before it, or pass the pre-isolation environment to that subprocess."}
- [ ] D7 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest discover -s plugins/t3-workflow/tests, focused on the isolation guard","expected":"The structural check rejects both copies and names the class. The sentinel run shows a write for the first copy, and the unchanged files pass with the metrics override unset and set to 1.","invariant":"The normal-suite guard fails when any test class, in any discovered Python entry point, has neither verified early isolation nor a reviewed exemption.","scenario":"In a temporary copy of a file that already has one isolated fixture class, add a plain unittest.TestCase without setUp whose test method runs a real gate command with the inherited environment. In a second copy, delete the complete setUp of an isolated class."}
- [ ] D7 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest discover -s plugins/t3-workflow/tests, focused on the isolation guard","expected":"The structural guard rejects the deletion copy and names its class. The runnable unisolated control reaches the gate and creates an observation under the sentinel HOME. The isolated control leaves the sentinel store empty.","invariant":"The normal-suite guard detects complete loss of fixture isolation, and its runtime control proves that the real recorder writes under a sentinel HOME when isolation is missing.","scenario":"Delete the entire setUp in one temporary invocation-error test copy. In a companion runnable copy, initialize the test repository and workflow state independently of the isolation hook and run the real gate under metrics-enabled sentinel HOME. Run an isolated control under both supported metrics overrides."}
