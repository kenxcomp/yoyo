# PRD: Pre-PR Visual Fidelity Judge Hard Gate for UI-Locked Tasks

Target branch: `main`. Baseline: `f5739c8e50a3c0a915f97ca47eb4962dcc5a13c3`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Summary" through "Completion evidence" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Design and implement a code- and script-enforced Pre-PR Visual Fidelity Judge Hard Gate in t3-workflow and t3-cr-loop for UI tasks developed from locked design prototypes.

## Goal & User Scenario
Real-world postmortem (Kenotex PR #1071, Mac Focus first screen): a UI task built against a fixed 1280x800 HTML design prototype passed 1,223 unit tests, 22/22 interactive UI checks, and 10 rounds of multi-model CR, and auto-merged under Autonomous Mode — yet opened severely broken on a standard Mac large window (~1700-1920 x 1050-1150): fixed 1280x800 coordinates pinned the layout to the top-left leaving >60% empty black void on the bottom-right, stretched list rows to 1000+pt with trailing checkboxes stranded at the far right edge, clipped collapsed arcs mid-screen, and hardcoded top-bar spacing opened a 100+pt gap between Collapse/All day and Note. Root causes: (1) PRD/plan omitted large-window responsive rules for a fixed-size prototype; (2) UI capture ran only at 1320x890 and caught a collapsed screenshot mid-animation without the Note button in frame; (3) 10 CR rounds inspected code and narrow-window logic only; (4) no hard pre-PR visual-fidelity comparison gate blocked push/PR/merge.

## Locked Decisions
1. Trigger Scope (Zero Overhead on Non-UI Tasks):
   - Applies ONLY to UI tasks built from a locked design/prototype (e.g., handoffs carrying UI_SIGN_OFF=completed or Step 2a dual-model / external-handoff locked UI tasks with non-empty uiMockupRef or explicit visual-gate activation).
   - Pure backend, CLI, docs, or no-design-prototype tasks bypass the visual gate completely with zero extra steps or overhead.
2. Two-Point Execution & Freshness Loop (Prevent Late CR Rework):
   - Stage 1 (Plan Strengthening): when a task carries a fixed-size UI prototype/mockup, the locked plan (prd.md / design.md or planDocRef) MUST explicitly define responsive, large-window/multi-viewport layout, centering/max-width, and alignment rules rather than leaving large-window behavior unspecified.
   - Stage 2 End (First-Run Visual Judge): at the end of Stage 2 calibration (before handing off to Stage 3 CR), the worker MUST capture settled real-app screenshots across required viewports/states and invoke an independent Visual Judge subagent via delegate_task; the worker fixes all reported discrepancies and re-captures until Judge returns PASS (or obtains an explicit Coordinator waiver), avoiding 10 rounds of wasted CR on broken layouts.
   - Stage 3 Pre-PR Freshness Check: before push / opening PR, hard gates verify that the recorded visual gate verdict (PASS or Coordinator waiver) is fresh for the final candidate HEAD. If Stage 3 CR commits touch UI-relevant files (or invalidate the recorded UI-file tree fingerprint / HEAD binding), the prior Stage 2 PASS automatically becomes stale and MUST be re-captured and re-judged before publishing; if Stage 3 made zero UI-relevant code changes (or no code changes since the verified PASS), the Stage 2 PASS can be reused cleanly without redundant re-capture.
3. Multi-Viewport Settled Real-App Capture Contract:
   - Captures MUST be taken after all animations and transitions have completely settled (never mid-transition), with complete window chrome / top bar / navigation buttons in frame.
   - Desktop / macOS UI tasks MUST cover BOTH 1280x800 standard window AND 1800x1100 large window across primary states (e.g., expanded/collapsed, light/dark themes or primary themes/states).
   - Mobile and Web UI tasks MUST cover corresponding multi-viewport settled captures (e.g., compact + regular/large viewport, primary states and themes).
4. Independent Visual Judge Subagent & Coordinator Waiver (Amnesty) Mechanism:
   - The Visual Judge runs as an independent subagent via delegate_task comparing the captured multi-viewport settled real-app screenshots against the locked design artifact(s) on: overall proportion and large-window balance/centering/max-width, control spacing and alignment, top-bar/navigation element completeness, clipping/overlap/truncation, and light/dark theme readability.
   - Model routing reuses existing 15-role model-settings configuration (preferring multimodal-capable UI/review roles such as UI_A / CR_REVIEWER with task-level override support). Do NOT add a 16th role to model-settings.
   - Waiver (Amnesty) rule: for genuine unfixable discrepancies (e.g., hard OS/framework limitations or severe performance degradation), the worker MUST NEVER skip, suppress, or silently downgrade; the worker MUST pause via decision.required carrying before/after screenshots and concrete technical justification to request Coordinator waiver approval.
   - Autonomous Mode Governance Boundary: under Autonomous Mode (ACTIVE=1), visual waivers are tagged high-risk and may be auto-approved ONLY when strict objective preconditions pass (discrepancy is strictly localized to a documented OS/framework hard limitation or severe performance regression, with before/after screenshot paths and concrete evidence attached; global layout drift, missing/clipped elements, or broken alignment MUST NEVER be auto-waived — reject back to worker fix or escalate to Checklist B for human decision). Every autonomous visual waiver decision MUST log all availableOptions[] and screenshot evidence paths to the audit ledger/panel. Under non-autonomous mode (ACTIVE=0), standing rules MUST NEVER auto-approve visual waivers (human Coordinator decision required).
5. Code- & Script-Level Hard Enforcement Points:
   - Persist worktree-private visual gate state in t3-workflow-state.json (backward-compatible schema extension; keep screenshot/evidence files outside git checkout so tree-clean stays clean), binding exact HEAD SHA, UI-file fingerprint/tree hash, required viewport matrix, Judge run/result (PASS/FAIL + findings), or Coordinator-approved waiver audit/decision reference.
   - Enforce hard blocking (fail-closed when visual gate is required and neither fresh PASS nor fresh Coordinator waiver exists):
     * t3-cr-state.sh verify-final-gate (blocks FINAL_GATE_OK=1 before push/PR);
     * t3-flow.py delivery/publication validation (blocks task.completed / pr.published receipts and Dispatcher verify-merge);
     * t3-test-gate.py PreToolUse hook (blocks raw git push in a visual-gate-required worktree when unsatisfied/stale on current HEAD).
   - Update affected workflow skills, references, routing diagrams, and bilingual READMEs (t3-branch-coordinator, t3-branch-dispatcher, t3-cr-loop-pr, t3-autonomous-mode, t3-tri-plan, t3-tdd-adversarial, stage2/stage3/coordinator-templates/communication references, and README / README_CN / plugin READMEs).

## Non-Goals
- Do NOT add a 16th role (VISUAL_JUDGE) to plugins/t3-workflow/model-settings/ (keep the 15-role schema, profiles, presets, recommendations, and downgrade logic untouched).
- Do NOT add overhead or blocking checks to pure backend, CLI, docs, or non-design-locked tasks.
- Do NOT build an automated pixel-diff image rendering engine (visual fidelity judgment is performed by the independent multimodal Visual Judge subagent to avoid brittle font/antialiasing false positives).
- Do NOT break backward compatibility with existing t3-workflow-state.json files or in-flight tasks lacking visual-gate fields.
- Do NOT touch plugins/t3-workflow/kerrigan/ or plugins/t3-workflow/buildoutputs/ (owned by parallel in-flight tasks).

## Remaining Assumptions
- Keep new production modules cohesive and well-scoped (extract clean helper modules under plugins/t3-workflow/ rather than bloating already-large files; keep production files concise, target <= 500 lines per new module).
- Peer inquiry authorization: authorized to use the peer-inquiry protocol if a local resource or peer fact blocks execution.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Completion evidence (from the launch command)
- New unit and contract tests proving backward-compatible visual-gate state schema in t3-workflow-state.json (HEAD binding, UI-file fingerprint freshness, viewport matrix, PASS verdict, and Coordinator waiver binding) with full bypass for non-UI/no-design tasks and historical state files
- New unit and contract tests proving hard fail-closed enforcement across t3-cr-state.sh verify-final-gate, t3-flow.py result/pr.published/verify-merge, and t3-test-gate.py PreToolUse git-push guard when a UI-locked task lacks a fresh Visual Judge PASS or valid Coordinator waiver on current HEAD
- New unit and contract tests proving Stage 2 PASS reuse when Stage 3 CR touches no UI-relevant files and automatic staleness invalidation when Stage 3 CR modifies UI-relevant files
- New unit and contract tests proving Autonomous Mode visual waiver governance: localized OS/framework limitation or severe performance regression with before/after screenshots logs high-risk audit with all availableOptions[]; global layout drift, missing elements, or severe clipping is rejected from auto-waiver; standing rules never auto-approve visual waivers under ACTIVE=0
- Updated workflow skills, references, routing diagrams, and bilingual READMEs (t3-branch-coordinator, t3-branch-dispatcher, t3-cr-loop-pr, t3-autonomous-mode, t3-tri-plan, stage references, and install-skills.sh --check passing)
- Existing regression suites pass cleanly on FINAL_SHA: plugins/t3-workflow/tests/, plugins/t3-cr-loop/scripts/test-t3-cr-*.sh, plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh, test-t3-workflow-state.sh, test-t3-autonomous-state.sh, and test-t3-handoff.sh
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 t3-cr-loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed in the current code)

Paths are relative to `plugins/t3-workflow/` unless they start elsewhere. Verify each before relying on it.

- B1. `scripts/t3-workflow-state.sh` is the only writer of `t3-workflow-state.json`. It holds a strict typed JSON engine in Perl under one lock, with a closed key set. `testGate` is the precedent for an optional section: it is added when missing, cannot be written by `init`/`patch`, and has its own compare-and-swap command (`update-test-gate --expected-revision`). `references/workflow-state.schema.json` documents the same closed shape. An older installed script refuses a state file with an unknown top-level key.
- B2. `taskMeta.uiMockupRef` and `taskMeta.uiConstraints` exist as free strings. `communication/delivery.py` `validate_launch_payload` accepts them at launch, `communication/state.py` `scope_hash` binds them into the flow record, and `check_owner` refuses a later change. No field says whether a mockup has a fixed size, which platform the task has, or that a visual gate applies.
- B3. `communication/state.py` `verify_success` is the common check of a stage or task completion. `scripts/t3-flow.py result` calls it for the Worker. `result --pr-published` does not call it. It checks only `publishAuthorized`, `crState.publishStatus` and the PR URL. Archived and `--receipt-id` replays are read-only.
- B4. `communication/group_commands.py` `verify_merge_gate` decides from the group record, the frozen command and a host-supplied `pr_observation`. It reads no task worktree and no workflow state today. Existing callers and tests pass small observations without visual evidence.
- B5. `plugins/t3-cr-loop/scripts/t3-cr-state.sh` `cmd_verify_final_gate` reads `t3-workflow-state.json` through inline Perl only when the file exists. The inline reader ignores its own errors (`exit 0`, `|| true`), so an unreadable file does not block. `t3-cr-loop` can be installed without `t3-workflow`. The two plugins find each other only by a relative path or the installed skill link.
- B6. `scripts/t3-test-gate.py hook` runs `policy/test_gate.py` `evaluate_command` for each shell command. Commands are expanded into segments with their working directories (`expand_commands`). `discover_context` finds the governing state, and releases a worktree when its stage is `completed` or `cleaned-up`. It returns nothing for a damaged state file. Parse failures of the hook input allow the command. Registered delegates resolve to the host state with the role `child-delegate`. There is no classification of `git push`. The hook is an optional installation.
- B7. `check-stage-ready --for stage2|stage3` is the readiness gate for each stage change, and `verify_success` uses it. `record-calibration` binds `implementedSha` to HEAD.
- B8. `scripts/t3-autonomous-state.sh` `evaluate-risk` and `record-decision` share one evaluator. Every category except `pr-auto-merge` and `external-blocker-requires-human` is allowed while `ACTIVE=1`, whatever its flags say. `record-decision` requires a non-empty `availableOptions`, `recommendedChoice`, `rationale` and `evidence`. A visual waiver needs a new objective refusal here. `queue-pending` (Checklist B) stores any category, but `references/autonomous-mode-protocol.md` section 2B reserves it for `external-blocker-requires-human`. Locked Decision 4 adds refused visual waivers to it.
- B9. `standing/registry.py` `CATEGORIES` is an exact allow-list. A category with `_never` or an unknown category is never eligible. `ui-design-signoff`, `ux-interaction-5a` and `product-fork` are eligible for `group.command task.resolve` and `choice`, so a waiver request filed under one of them could be approved by a rule.
- B10. A Worker pauses with `decision.required` (`references/incident.md`, `references/event.schema.json`, closed `decisionKind` values). In a group the Dispatcher relays it and the Main Window answers with `task.resolve`, which carries `decisionId` and `choice`. The Worker gets the resolution as free text through `prepare --resolution`. `references/group-command.schema.json` is closed.
- B11. `ownership.allDelegates[]` records each subagent with a free `role` string, `taskId`, `childThreadId`, `terminalState` and `headSha`. `check_owner` refuses completion while a delegate is active.
- B12. Model batches come from `model-settings/panel.py batch --roles`. `UI_A`, `UI_B`, `CR_REVIEWER` and `CR_COUNCIL` exist. A batch may ask for `UI_A` alone. Each batch leaves an immutable receipt.
- B13. All agents run as the same local user. A local gate can stop omission, stale evidence and mistakes. It cannot stop a deliberate forgery by the same user. Existing gates have the same limit.
- B14. A retina capture of a 1280x800 window has 2560x1600 pixels. PNG and JPEG sizes can be read from the file header with the Python standard library.
- B15. The plugin supports macOS system Python 3.9, the standard library only, Bash 3.2 and core Perl. Runtime files are listed by name in `scripts/install-skills.sh` and `tests/test_install.py`.
- B16. The routing SVGs are hand-written, one file per language, and `tests/test_routing_diagrams.py` checks both languages for equal structure. `docs/images/tools/gen_business_flow_svg.py` generates both business-flow SVGs.

## Functional requirements

### R1. Activation and bypass
- R1.1 A new task with a non-empty `uiMockupRef`, or with an explicit activation, requires the visual gate. The activation is recorded once and is visible to the Worker, the Dispatcher and each gate.
- R1.2 A task without both has no visual gate section or a neutral one, runs no extra command, reads no extra file in the hook path beyond what is read today, and gives byte-identical gate output.
- R1.3 A state file or flow record that was created before this feature stays valid and is not blocked, even with a non-empty `uiMockupRef`. The design must define how "created before" is told apart from "requirement was dropped or removed".
- R1.4 A Worker cannot clear or weaken an activated requirement through `init`, `patch`, a missing section or a different `uiMockupRef`. An explicit activation can be added later by the Coordinator. The design must define how.

### R2. Plan strengthening (Stage 1)
- R2.1 For a gated task with a fixed-size prototype, the locked plan contains explicit rules for large windows and several viewports: behavior between and above the prototype size, centering or maximum width, and alignment and spacing.
- R2.2 The stage gate from Stage 1 to Stage 2 checks by code that these rules are present and bound to the committed plan. A Worker that does not say whether the prototype has a fixed size is treated as fixed-size. The check looks at presence and structure. Quality stays with the plan review.

### R3. Capture contract
- R3.1 The required matrix is a set of viewport, state and theme cells. It is fixed before the first Judge run and derives its minimum from the platform: desktop needs 1280x800 and 1800x1100; mobile and web need at least a compact and a large viewport. Primary states and themes come from the plan. A Worker can add cells but not go below the minimum.
- R3.2 Each capture is recorded with its cell, absolute path outside every Git checkout, content digest, image size, the HEAD it was taken from and the statement how the settled state was reached. The code checks that the file exists, is an image, has the digest and has a size that fits the viewport at a whole display scale.
- R3.3 A missing cell, a duplicate file for two cells, a wrong size or a path inside a checkout is refused. Settled animation and complete chrome cannot be proven from a file header. They are declared per capture and judged by the Visual Judge as explicit questions.

### R4. Visual Judge
- R4.1 The Judge runs through `delegate_task` as a fresh read-only subagent, with a batch receipt from an existing role. The default role and the task-level override are defined. The model must accept images. The design must define what happens when it does not.
- R4.2 The prompt is a fixed reference with the locked design artifacts, the matrix and capture paths, the plan's large-window rules and the five fidelity dimensions of Locked Decision 4 plus settled state and complete chrome. It carries no opinion of the implementer.
- R4.3 The reply is a closed JSON structure: a verdict for each cell and dimension, findings with severity, cell and evidence, and the total verdict. The code computes the total. A PASS with an open blocking finding, a missing cell or a missing dimension is refused.
- R4.4 A result is bound to the registered delegate, its run, the exact HEAD, the UI fingerprint, the matrix and the capture digests. A result for other inputs is refused.
- R4.5 FAIL results stay in a bounded history. A later PASS needs a new Judge run on new captures. The same captures cannot be judged again until they pass, except after an invalid reply.

### R5. Fingerprint and freshness
- R5.1 The gate has one evaluator with a clear result: `not_required`, `pass`, `waived`, `missing`, `stale`, `failed` or `invalid`, with a reason. All enforcement points use it, or prove by a contract test that they give the same answer.
- R5.2 The fingerprint covers all UI-relevant tracked files at a commit, by path and blob. The design must define which files are UI-relevant, who can change this selection and how an unlisted file is treated. An uncertain file counts as UI-relevant.
- R5.3 A later HEAD reuses the PASS only when the fingerprint is the same and the recorded HEAD is an ancestor, or a rebase kept the same UI content. The design must define rebase, amended commits and a target branch that changed UI files.
- R5.4 Added, removed and renamed UI files, and a mode change, make the PASS stale. A dirty working tree is never fresh for capture.
- R5.5 The design must define whether a changed design artifact makes the PASS stale.

### R6. Waiver
- R6.1 A waiver request names the exact open findings, their class, the technical cause with a source, and before/after screenshot paths. It pauses the task with `decision.required`.
- R6.2 A recorded waiver covers only the named findings on the same fingerprint, matrix and captures. It refers to an authenticated decision: the resolved group decision or the autonomous audit entry. A Worker cannot create one alone. New or remaining findings still block.
- R6.3 With `ACTIVE=1` the evaluator tags every visual waiver as high risk. It allows only a localized finding with a documented OS or framework limit, or a measured severe performance regression, with before/after screenshots and evidence. Global layout drift, missing or clipped elements and broken alignment are refused, with a machine-readable next step: fix by the Worker, or Checklist B.
- R6.4 The refusal also holds when the request uses another category. The design must define how a waiver is recognized without its category.
- R6.5 With `ACTIVE=0` no standing rule can approve a waiver, under any category.
- R6.6 Each autonomous decision, allowed or refused, leaves all options and screenshot paths in the audit ledger and the panel.

### R7. Enforcement
- R7.1 `verify-final-gate` gives `FINAL_GATE_OK=0` with a reason for a required gate without a fresh PASS or waiver. A state file that is damaged or cannot be evaluated blocks when the gate is required or when this cannot be determined.
- R7.2 `result` refuses `task.completed`. `result --pr-published` refuses the receipt. Read-only replays of old receipts stay possible.
- R7.3 `verify-merge` holds the merge when the task requires the gate and the evidence for exactly `expectedHeadSha` is missing, stale or cannot be read. The Dispatcher does not trust the Worker's prose. The design must name the source of the evidence, and the result after the worktree was removed.
- R7.4 The hook blocks each form of `git push` that publishes from a gated worktree: options before `push`, `git -C`, wrappers, `cd` chains and exact-SHA refspecs. A push from a child worktree of the task is also covered. A dry run and pushes from other worktrees are not blocked. After `completed` the gate still applies to a push of a stale HEAD.
- R7.5 `check-stage-ready --for stage3` refuses the change to Stage 3 for a gated task without a fresh PASS or waiver. This implements Locked Decision 2, Stage 2 End. The design must keep the Stage 3 path usable when a CR fix makes the PASS stale: the Worker can fix, capture and judge again within Stage 3.
- R7.6 Each refusal names the state and the next command in English.

### R8. Skills, docs and diagrams
- R8.1 The skills and references of Locked Decision 5 describe the steps. Details live in one new on-demand reference in `references/`. Entry points get short pointers, and context cards of tasks without the gate do not grow.
- R8.2 The routing SVGs show the gate in both languages, stay well-formed, keep the same structure, and have no overlapping or clipped text.
- R8.3 All bilingual READMEs stay in step. New runtime files are registered in `scripts/install-skills.sh` and `tests/test_install.py`.

## Compatibility
- Existing command names, output keys, exit codes, receipts, lock order and record versions do not change for tasks without the gate.
- The frozen schemas `group-command`, `group-notification`, `command` and `event` change only if the design shows that nothing else works.
- `t3-cr-loop` without `t3-workflow` keeps its present behavior.
- New production files stay below 500 lines. Files already above the limit get only small hooks.
- Target size: at most about 8 new production files and 900 to 1200 production lines, without docs, tests and diagrams. If the design needs more, it must say why and what could be cut.

## Acceptance criteria
- AC1. Historical state files and flow records, with and without `uiMockupRef`, and new tasks without a mockup pass each gate with unchanged output.
- AC2. A new task with a mockup or explicit activation is gated from its launch, and no `init`, `patch` or removed section lifts it.
- AC3. Stage 1 to Stage 2 is refused for a fixed-size prototype while the committed plan lacks one of the required large-window rules, and is allowed when all are present.
- AC4. A desktop matrix without 1800x1100 or 1280x800, a missing cell, a wrong size, a duplicate, a changed or a missing file, or a path in a checkout is refused. A 2x capture is accepted.
- AC5. A Judge reply with a missing cell or dimension, an inconsistent verdict, an unknown field, or for another HEAD, fingerprint or capture set is refused. A valid PASS and a valid FAIL are recorded.
- AC6. A commit without UI-relevant changes keeps the PASS. A changed, added, removed or renamed UI-relevant file, or an uncertain file, makes it stale in each enforcement point.
- AC7. With a missing, stale, failed or invalid gate, `verify-final-gate`, `result`, `result --pr-published`, `verify-merge`, `check-stage-ready --for stage3` and the push hook all refuse. With a fresh PASS or a valid waiver all allow.
- AC8. The hook blocks all push forms of R7.4 and does not affect other Git commands or other worktrees.
- AC9. With `ACTIVE=1` a localized OS or framework limit, or a measured performance regression, with both screenshots is allowed as `high` and recorded with all options and paths. Layout drift, missing or clipped elements, broken alignment, and missing evidence are refused, also under another category name.
- AC10. With `ACTIVE=0` a standing decision for a visual waiver is refused under each category.
- AC11. A waiver without an authenticated decision, for other findings or for another fingerprint does not open a gate.
- AC12. The model-settings folder is unchanged, and the Judge batch uses an existing role.
- AC13. All SVGs parse, both languages have the same structure, and the READMEs, skills and references name the gate. `install-skills.sh --check` passes in a temporary target.
- AC14. Each existing suite named in `CLAUDE.md` passes without weakened assertions.

## Open technical questions for the design
1. Where the single evaluator lives (Python module, Perl in the state script, or both with a parity test), and how `t3-cr-state.sh` reaches it when it is installed on its own.
2. How the requirement is recorded so that both the Worker's state and the Dispatcher's flow record know it, and an old record stays free.
3. Which files are UI-relevant by default, and how a project or plan narrows this without a loophole. Compare "everything except a safe list" with "a declared list".
4. How `verify-merge` gets evidence that it can trust: the live task worktree, a digest in the completion or publication receipt, or both.
5. How a waiver is bound to an authenticated decision without a change of the frozen group schemas, for grouped, ungrouped and autonomous tasks.
6. How the plan check of R2 is made deterministic without parsing prose, for Trellis and `planDocRef` plans, including plans outside the repository.
7. How the hook classifies `git push` with the existing segment parser, and its behavior on errors (fail closed only for gated worktrees).
8. Which concurrency and crash cases exist between capture, Judge run, recording and a new commit.
9. Which parts could be left out of the first version without weakening a locked decision.
