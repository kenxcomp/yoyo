# PRD: Shadow Policy & Feedback Collection Closure + Test Metrics Isolation

Target branch: `main`. Baseline: `f5739c8e50a3c0a915f97ca47eb4962dcc5a13c3`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Summary" through "Completion evidence" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Close the observability data gaps blocking Phase 4.6/4.7 evaluation in t3-workflow and eliminate synthetic unit-test pollution of ~/.t3-workflow-observations.

## Goal & User Scenario
A live t3-insights review on 2026-12-27 revealed three concrete root gaps that prevent reliable Phase 4.6/4.7 (Auto execution-tier / shadow-policy) evaluation:
1. Shadow policy & omitted-reviewer blind spot: across 433 observed tasks (100 deliveries), only 8 tasks emitted policy shadow events (yoyo: 1, kenotex: 6) and 7 of 8 lacked frozen reviewer omission order (unknown_omissions=7), leaving t3-policy.py replay with observed_discoveries_by_omitted_reviewers=null.
2. Delivery feedback blind spot: 0 of 100 deliveries recorded post-delivery quality feedback (with_feedback=0), and no lightweight CLI/workflow hook exists during merge/settlement to capture clean vs regression feedback without violating the rule that silence never implies clean delivery.
3. Synthetic unit-test pollution of real ~/.t3-workflow-observations: real projects (yoyo, kenotex) had 0 invocation-errors, yet overview reported 343 invocation-errors and ~250 flaky-or-env events across 267 phantom project directories in ~/.t3-workflow-observations! Root cause verified in codebase: 10 test/support files (test_invocation_error.py, cross_repo_support.py, settlement_support.py, test_retirement_plan_unit.py, test_retirement_shared.py, test_settlement_unit.py, test_settlement.py, test_standing_concurrency.py, test_standing_group_rules.py, test_standing_groups.py) run workflow/test-gate CLIs without isolating HOME or setting T3_WORKFLOW_METRICS=0, writing synthetic failures into the user's real ~/.t3-workflow-observations whenever global metrics=true.

## Locked Decisions
1. Automatic Shadow Policy & Frozen Reviewer Order Emission on Grouped Task Launch/Prepare:
   - Ensure grouped task launches and prepare flows (communication/delivery.py, communication/group_commands.py, policy/routing.py, and t3-branch-coordinator / t3-branch-dispatcher skills/references) consistently emit a valid policy quality event (actual, recommended, risk, policy_version) when metrics collection is enabled, AND freeze the declared reviewer order so omitted_reviewers is populated deterministically (eliminating unknown_omissions in shadow and t3-policy.py replay).
   - Preserve fail-open behavior (observability/metrics failure MUST NEVER block or mutate workflow execution or delivery gates) and preserve exact backward compatibility for existing tasks lacking policy events.
2. Lightweight Post-Merge / Post-Delivery Feedback Capture:
   - Provide an explicit, idempotent, human/operator-triggered feedback recording path (via t3-quality.py / documented coordinator merge/settle workflow prompt & reference) supporting clean delivery vs regression/defect feedback with stable event_id and verified task scope, strictly honoring the invariant that silence/missing feedback is NEVER inferred as clean delivery.
3. Complete Test Metrics Isolation + Guard + Safe Controlled Cleanup of Phantom Observation Dirs:
   - Isolate HOME / T3_WORKFLOW_METRICS=0 across all unisolated test files and support fixtures in plugins/t3-workflow/tests/ (covering test_invocation_error.py, cross_repo_support.py, settlement_support.py, test_retirement_plan_unit.py, test_retirement_shared.py, test_settlement_unit.py, test_settlement.py, test_standing_concurrency.py, test_standing_group_rules.py, test_standing_groups.py, and any other test under plugins/ that can write to ~/.t3-workflow-observations).
   - Add a regression guard test proving that running the test suite with global metrics enabled writes ZERO entries into the host $HOME/.t3-workflow-observations.
   - Add a safe, dry-run-by-default cleanup subcommand (e.g., under t3-insights.py or t3-quality.py) that classifies and previews obvious synthetic/phantom test observation directories (requiring explicit opt-in flag to delete, never deleting directories matching known/active real repositories or directories with valid real deliveries unless explicitly targeted, and fail-closed on symlinks/unsafe paths).
4. Documentation & Regression Coverage:
   - Update affected references and skills (references/observability.md, references/insights.md, references/policy.md, skills/t3-insights/SKILL.md, skills/t3-branch-coordinator/SKILL.md, skills/t3-branch-dispatcher/SKILL.md, and affected bilingual README sections if CLI surface changes).

## Non-Goals
- Do NOT enable Phase 4.6/4.7 live automatic tier downgrading, dynamic effort switching, or reviewer reduction.
- Do NOT modify the 15-role model-settings schema, presets, or recommendations.
- Do NOT infer clean delivery from silence or auto-submit fabricated feedback.
- Do NOT touch plugins/t3-workflow/kerrigan/, plugins/t3-workflow/buildoutputs/, or visual-judge subsystems (owned by parallel in-flight tasks).

## Remaining Assumptions
- Keep new production modules concise and cohesive (target <= 500 lines per new production file; avoid bloating existing large files).
- Peer inquiry authorization: authorized to use the peer-inquiry protocol if a local resource or peer fact blocks execution.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Completion evidence (from the launch command)
- New unit and contract tests proving grouped task launch and prepare automatically emit valid policy quality events with frozen reviewer order and deterministic omitted_reviewers (eliminating unknown_omissions in t3-insights quality and t3-policy.py replay) while staying strictly fail-open
- New unit and contract tests proving explicit idempotent post-delivery feedback capture records clean and defect feedback into t3-insights quality without ever inferring clean delivery from silence
- All unisolated test files fixed and regression-guarded so running plugins/t3-workflow tests with global metrics enabled writes zero files to real HOME/.t3-workflow-observations
- New unit and contract tests proving dry-run-by-default phantom observation cleanup safely previews and removes only verified synthetic test observation directories without touching real repo observations or following symlinks
- Updated observability, insights, policy, coordinator, and dispatcher references/skills with install-skills.sh --check passing
- Existing regression suites pass cleanly on FINAL_SHA: plugins/t3-workflow/tests/, plugins/t3-workflow/observability/, test-t3-workflow-state.sh, test-t3-autonomous-state.sh, and test-t3-handoff.sh
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 t3-cr-loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed in the current code; verify each before relying on it)

Paths are relative to `plugins/t3-workflow/`.

### Shadow policy
- `scripts/t3-flow.py` `coordinator()` calls `policy/dispatch.py` `configure()` on every initial prepare, grouped or not. After the flow record is saved, `observe()` calls `policy/routing.py` `record()` if `configure()` returned a comparison. The event ID is always `initial-strategy`, and the scope is (project key, `--coordinator`, task). For a grouped task `--coordinator` is the immutable `groupScopeId`.
- `configure()` pops `risk`, `reviewers` and `strategy` from the launch brief, so the Worker message never contains them. It returns no comparison when `risk` is absent (`assessmentStatus: "missing"`) or invalid, and none when neither a tier nor the shadow toggle is set. The coordinator skill and the brief description in `references/communication.md` do not ask for `risk` outside routine review, and never for `reviewers`. This is the cause of the missing events: shadow is effective on this machine (`tier: auto`), metrics are on, and still most launches leave no policy event.
- In the local store there are 8 policy events. 7 have `actual: deep` and `recommended: deep` with an assessment and no `reviewers`. One is Standard with one reviewer. Only one `finding` quality event exists.
- `routing.evaluate()` adds `reviewers` and `omitted_reviewers` only if slots were given or the actual tier is `direct`. `quality_report.py` counts an event without `omitted_reviewers` as `unknown_omissions`. `replay()` counts an event without `reviewers` as `unknown_order` (except Direct), and skips an event without `assessment` as `missing_assessments`.
- For a recommendation of `deep` or `critical` nothing is omitted, so the correct value is the empty list, not an absent field.
- `record_quality()` is create-only per event ID. The same body is a replay, and a different body for the same ID is a conflict that keeps the first record.
- `configure()` stores `policyInputs` as a digest of the coordinator inputs in the flow record and compares it on `--retry`. `group_store.verify_frozen_launch_payload()` requires the brief given to `prepare` to equal the payload frozen by `group submit`, apart from `modelConfig`. Existing records and frozen payloads without the new inputs must continue to work, including retries.
- `references/policy.md` says never to guess low risk, to keep the safe route with missing evidence, and never to select reviewers after seeing results. `quality-event.schema.json` and `risk.schema.json` are closed. An older installed reader counts a saved row with an unknown field as malformed.
- `local-direct-legacy` and `remote-legacy` launches do not go through `prepare`. `t3-policy.py evaluate --record` is the existing path for them.
- CR council slot names are free text chosen when `t3-cr-state.sh prepare --slots` runs. `policy/standard.py` uses `slot1`. A finding from a reviewer outside the declared order counts as `unmatched_reports`.

### Feedback
- `scripts/t3-quality.py feedback` records an outcome of `regression`, `reopen`, `rollback` or `clean`, and needs an event ID chosen by the caller. Scope comes from a workflow state file, or from `--coordinator` with `--task`, which is not checked against any record. After a worktree has been removed only the second form is available.
- No skill or reference for merge, settlement or cleanup mentions feedback.
- A second feedback event for one task is legitimate, for example `clean` after the merge and `regression` a week later. `feedback_tasks` counts tasks per outcome and may overlap.
- `t3-quality.py` exits with "collection disabled" if metrics are off.

### Test pollution
- The store has about 290 project directories. About 280 have exactly one coordinator scope and one task, at most 11 rows, and only `quality` rows of kind `test`. The largest real projects have thousands of rows of several kinds (`start`, `command`, `result`, `gate`, `contribution`). A few small directories have only `contribution` rows or a single `comparison` row, or one flow start without a gate.
- The project directory name is SHA-256 of the project key, and the project key is SHA-256 of the Git common directory path. A directory cannot be mapped back to a path. A known repository can be mapped forward.
- `SidebarFixture.setUp()` in `tests/sidebar_support.py` and `GroupFixture.setUp()` in `tests/standing_group_support.py` already replace HOME. `cross_repo_support.py` and several listed settlement, retirement and standing files inherit one of them. `tests/test_invocation_error.py` copies the whole environment and has no isolation.
- A probe ran every test file of `plugins/` with a fresh HOME whose global preferences have `metrics: true`, and counted the observation files. Its result is in the section "Probe result" below.
- `observability/retention.py` `prune()` is the existing safe pattern: project-scoped, dry-run by default, exclusive non-blocking lock, no symlinks, and it leaves empty hashed directories. It needs a known project, so it cannot remove phantom directories.

### Probe result

The probe was still running when this PRD was pinned. The first 27 of 76 files wrote nothing, among them `test_standing_concurrency.py`, `test_test_gate.py`, `test_flow.py` and `test_standard.py`. The complete table goes to `research/test-isolation-probe.md` in the task directory before the execution plan is written. The design must not assume which files write. It treats every file named in the locked decision as in scope and relies on the guard as proof. A single file can take between 1 and 190 seconds on a loaded machine, so a guard that runs all suites again inside one test is not acceptable without a time bound.

## Requirements

### R1 Policy event for every local grouped launch
1. With metrics collection on, each initial `local-v2` prepare of a grouped task stores exactly one valid policy event with `actual`, `recommended`, `risk`, `policy_version`, `reviewers` and `omitted_reviewers`. This holds for every combination of tier and shadow preference, and also if the launch brief has no `risk` or no `reviewers`.
2. When the coordinator did not supply an assessment, the value is derived only from facts frozen in the launch (execution tier, CR tier, Trellis, routine flag). The derivation is deterministic, never states a lower risk or a lower tier than these facts support, and never recommends less than the actual tier from missing evidence. Reports and replay must be able to distinguish derived values from a coordinator assessment, so that a derived value is never used as evidence for a downgrade.
3. The reviewer order is fixed before launch, stored with the event, and never changed by a retry, a resume or later stages. An explicit list wins. Without one a deterministic default applies. `omitted_reviewers` is always present for new events and may be empty.
4. The coordinator and dispatcher skills and the brief reference ask for `risk` and `reviewers` in each launch brief, and give one naming rule for reviewer slots that review rounds and finding events also use.
5. Recording never changes the launch arguments, the Worker message, the route, the CR tier, any gate or any exit code. Every failure in derivation or storage, including an unexpected exception, is contained. With metrics off nothing is stored and nothing is derived that can fail.
6. Existing flow records, frozen payloads, retries and stored events without the new data keep their exact behavior and are still counted as unknown. Nothing is backfilled.
7. An invalid supplied assessment keeps today's behavior for explicit tiers (refused) and for auto or shadow (launch continues).

### R2 Explicit delivery feedback
1. An operator can record `clean`, `regression`, `reopen` or `rollback` for one delivered task with one command, during merge or settlement and also after the worktree is gone.
2. The command checks that the task exists in the named scope before it writes. A wrong task, scope or project is refused with a clear message and nothing is written.
3. The event ID is stable. The same report again is an accepted replay. A different outcome with the same ID is reported as a conflict and keeps the first record. A later separate incident can be recorded.
4. Nothing records feedback without an explicit outcome from the operator. No default outcome, no timer and no automatic call from merge, settle, cleanup or a report. An unanswered question stays unknown.
5. The coordinator skill asks once, at a suitable point after merge or at settlement, says that no answer means unknown, and never blocks the merge or the settlement on the answer. Autonomous Mode and standing rules never answer it.
6. `t3-insights.py quality` shows the recorded feedback, and still shows unknown for tasks without it.
7. Existing calls of `t3-quality.py feedback` and `import` keep working.

### R3 Test isolation and guard
1. No test or shell suite under `plugins/` writes to `$HOME/.t3-workflow-observations` of the user who runs it, with global metrics on or off, and if `T3_WORKFLOW_METRICS` is unset or `1` in the calling environment.
2. All files named in the locked decision are covered, by their own isolation or by a verified shared fixture.
3. Tests that verify recording continue to do so in their own temporary HOME.
4. A guard test fails if a test file loses its isolation or a new file without isolation is added. It proves the zero-write property with a run under a sentinel HOME with global metrics on. It does not recurse into itself and has an acceptable duration in the normal suite.
5. The guard itself never reads or changes the user's real store.

### R4 Cleanup of phantom directories
1. A new subcommand lists candidates and changes nothing by default. Deletion needs an explicit flag.
2. A directory is a candidate only if every condition of a strict, documented synthetic signature holds. Anything unknown, malformed, interrupted, busy, recently written or not fully understood is kept and counted with a reason.
3. Never a candidate: a directory of a known repository, or one with a `start`, `command`, `result`, `gate`, `usage`, `contribution`, policy, finding, feedback or comparison record, unless the operator names that directory explicitly. An explicitly named directory still passes all path, ownership and lock checks.
4. The preview shows enough to decide: totals, the reason for each group, and a pseudonymous name per directory.
5. Symlinks, foreign owners, wrong modes, unexpected files and paths outside the store stop the deletion of that directory. The check and the deletion use the same open directory, so a replaced path cannot redirect the deletion.
6. A concurrent writer never loses a record. A partial failure leaves a state that a second run can finish, and the result says what was removed.
7. The implementation and its tests never run the deletion against the user's real store. Running it there is a later, separate decision of the user.

### R5 Documentation
The files named in locked decision 4 describe the new behavior. English and Chinese READMEs change together if the CLI surface that they describe changes. New runtime files are in the installer list, and `install-skills.sh --check` passes.

## Constraints
- Python standard library only, compatible with the Python versions that the existing suites support. No new dependency, service or daemon.
- `observability/` stays write-only toward the store. It never reads or changes workflow state files, flow records or group records in a way that affects gates. Read-only verification of a task scope for feedback is allowed.
- No raw path, thread ID, task ID, title or message in the store, in reports or in the cleanup output.
- Stored v1 rows remain readable. If a new field is necessary, state what an older installed reader does with it.
- Production files that are already large (`policy/test_gate.py`, `communication/group_commands.py`, `communication/continuation.py`) get no significant new logic.

## Acceptance criteria
- AC1: grouped prepare through the real CLI stores one complete policy event for each of these briefs: with `risk` and `reviewers`, with `risk` only, with neither; for tier unset, `auto` and explicit, with shadow on and off.
- AC2: `t3-insights.py quality` reports `unknown_omissions: 0` and `t3-policy.py replay` reports `unknown_order: 0` for a store that has only new events, and unchanged counts for old events.
- AC3: derived assessments are distinguishable, never lower than the frozen facts, and never appear as a `lower` recommendation.
- AC4: with metrics off, an unwritable store, a corrupt preferences file for metrics, or a failing recorder, the prepare output and the flow record are the same as without recording, apart from random IDs and times.
- AC5: a retry of a request that was prepared before the upgrade, and of one prepared after it, returns the identical payload and stores no second or conflicting policy event.
- AC6: feedback for `clean` and for each defect outcome is stored once, is idempotent, is refused for an unknown scope, and appears in `t3-insights.py quality`. A delivered and settled task without feedback stays unknown.
- AC7: a run of the test suites under a sentinel HOME with global metrics on leaves no entry in its store, and the guard detects a deliberately unisolated sample.
- AC8: the cleanup previews by default, removes only synthetic directories with the explicit flag, and keeps every protected, unsafe, busy or unclear directory, including swapped symlinks.
- AC9: documentation, installer check and all regression suites named under "Completion evidence" pass.

## Open technical questions for the design
These are engineering choices inside the locked scope. The design decides them.
1. How is a derived assessment represented, given closed schemas and older readers?
2. What is the default reviewer order without an explicit list, and how do review slot names stay consistent with it?
3. How does feedback verify a task after its worktree has been removed?
4. How does the guard prove the zero-write property for the whole suite within an acceptable time?
5. What is the exact synthetic signature, and how are known repositories supplied to the cleanup?
