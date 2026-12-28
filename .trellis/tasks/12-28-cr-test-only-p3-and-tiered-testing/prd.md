# PRD: CR Test-Only P3 Downgrade, Risk-Tiered UI Testing & Obsolete Test Pruning

Target branch: `main`. Baseline: `d2934cbc3d3c01ffb4cce32a377182926073d352`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Summary" through "Completion evidence" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Eliminate 'tests reviewing tests' CR churn and defensive over-testing on UI polish tasks across t3-cr-loop and t3-workflow, grounded in live multi-task Kenotex execution evidence.

## Goal & User Scenario
When AI workers execute UI styling, animation, color, copy, or small layout fixes, reviewers currently classify test-only assertion nitpicks or missing synthetic edge tests as blocking P2 findings (explicitly invited by t3-cr-state.sh P2 wording 'narrow-env test-only assumptions'). This stalls convergence on 4r/step-back gates, forces extra rebuilds, and incentivizes workers to write brittle 200+ line host-rendered pixel-sampling UI test harnesses plus full mutation test cycles for 20-line UI tweaks.

## Locked Decisions
1. Risk-Tiered Test-Only Finding Downgrade (CR Loop):
   - In `ui-light` and `small-direct` workflows (when production app code has 0 P0/P1 defects), findings that only concern test files (e.g. test assertion strictness, missing synthetic edge test, narrow-env test-only assumptions) without demonstrating a real production defect MUST be classified as non-blocking P3 (so `CR_LOOP_SKIP_P3=1` converges cleanly without triggering 4r pauses or 3-model step-back).
   - In `standard` and `high-risk` workflows, pure formal/stylistic test assertion nitpicks without a production defect also go to P3, while genuinely missing regression coverage on core business/data-safety paths remains eligible as P2.
   - Update `plugins/t3-cr-loop/scripts/t3-cr-state.sh` (prompt severity rubric, tier-aware guidance, and any deterministic classification/guard checks where appropriate), `review-protocol.md`, and `edge-cases.md`: remove 'narrow-env test-only assumptions' from the blocking P2 definition and require P1/P2 findings to cite either a concrete production-code defect or (in standard/high-risk) a real unverified core behavior gap.
2. Risk-Tiered Testing Rules (Eliminate Synthetic Pixel UI Tests & Mandatory Mutation Testing on UI Polish):
   - Preserve full Red/Blue adversarial contract tests and fail-first/mutation proof for high-risk core domains (DB, sync, auth, recurrence, persistence, concurrency, local APIs).
   - For UI styling, animation, color, copy, and localized layout tweaks: restrict automated tests to lightweight pure-function unit tests (explicitly forbid writing brittle host-rendered pixel-sampling UI harnesses solely to satisfy CR), verify visual/interactive behavior through real app screenshots/visual gate, and explicitly exempt small UI polish tasks from mandatory mutation testing (break-compile-red-revert-compile-green cycles).
   - Document clear coordinator routing guidance in `policy.md`, `test-scope.md`, `coordinator-templates.md`, `t3-tdd-adversarial/SKILL.md`, and `t3-branch-coordinator/SKILL.md` so UI polish routes cleanly to `ui-light` / `Direct` where appropriate.
3. Routine Obsolete UI Test Pruning:
   - Add explicit guidance and review checklist items across Stage 1/2 planning and CR review protocols requiring workers deleting or redesigning UI features to identify and remove obsolete layout/pixel snapshot tests rather than only adding new tests on top.

## Non-Goals
- Do NOT modify target business repositories (such as Kenotex's own AGENTS.md or .t3-test-gate.json).
- Do NOT weaken P0/P1 blocking gates or high-risk core-domain safety floors.
- Do NOT change `policy.md` Auto shadow-only mode into silent automatic tier downgrading.
- Do NOT implement machine-wide WIP caps (owned by parallel task machine-wip-cap-scheduler) or heavy-build/stale-build cancellation (deferred to a separate task).
- Do NOT touch files owned by in-flight yoyo-native-ui-bridge.

## Remaining Assumptions
- Existing `t3-cr-state.sh` CLI flags, ledger format, and `CR_LOOP_SKIP_P3` semantics remain strictly backward compatible.
- Update affected bilingual READMEs/docs only where behavior contracts change.
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Completion evidence (from the launch command)
- New Red-to-Green automated tests in plugins/t3-cr-loop verifying tier-aware prompt generation (ui-light vs standard vs high-risk), removal of test-only assumptions from P2 wording, test-only P3 classification/convergence behavior under CR_LOOP_SKIP_P3=1, and backward compatibility of existing CR state commands
- Updated protocol and skill documentation across plugins/t3-cr-loop and plugins/t3-workflow accurately reflecting risk-tiered UI testing (exempting UI polish from mutation testing and synthetic pixel-sampling harnesses), test-only P3 downgrade rules, and routine obsolete UI test pruning
- All affected t3-cr-loop and t3-workflow test suites pass cleanly on FINAL_SHA, including install-skills.sh --check and metrics isolation guard classification for any new test files
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed at the baseline; verify each before relying on it)

Paths are relative to `plugins/`.

### CR engine
- `t3-cr-loop/scripts/t3-cr-state.sh` `write_prompt()` builds one rubric for all tiers. The prompt never names the tier. The P2 line lists "narrow-env test-only assumptions" as an example of a blocking P2. The same phrase is in `t3-cr-loop/README.md` and its Chinese counterpart.
- The effective tier (`high-risk`, `standard`, `ui-light`; default `high-risk`) comes from `resolve_knobs()`: recorded escalation, then environment, state, config, default. It is resolved again by every command. `prepare` does not write it to the round `meta`. `small-direct` is an execution tier of t3-workflow (`meta.workflowTier`), not a CR tier, and its default route skips `/t3-cr-loop`. The engine has no input that says "small-direct".
- `parse-review.pl` accepts only a closed finding object (`severity reopens title location pattern still_wrong instances fix prevent`, plus merge fields). An unknown field invalidates a reviewer reply. Rounds that are open during an upgrade carry the old prompt, and their replies must still be accepted.
- `finish` treats P0, P1 and P2 as blocking, and P3 only with `CR_LOOP_SKIP_P3=0`. The verdict is `clean`, `p3-only` or `dirty`. Dirty rounds feed `dirty_since_step_back`, 4r (`RISK_PROMPT_MANDATORY`), the reopen breaker and the stop rules.
- With several reviewers, a merged finding must not have a lower severity than any contributing slot finding, and each blocking slot finding must be claimed or explicitly dismissed. With one reviewer, the merged result must equal the slot result. `t3-cr-observe.py` rejects a round if the severity in a ledger header differs from the merged severity, and it separately records `original_severity`. An engine-side reclassification therefore touches the merge check, the ledger fragment, the counters, `review.md`, the observer, the report and the finish replay. It must stay consistent across all of them.
- Existing user-confirmed ways to lower a severity are `accept-risk`, `downgrade-p1` and `adjudicate-scope`. `edge-cases.md` 4d states that in manual mode agents never silently downgrade findings. A rule-based classification must be visible and auditable, and that text must stay true.
- `t3-workflow/benchmarks` builds real prompts and compares sizes with a frozen baseline. The prompt has no digest contract, but it is sent for every slot, so its length matters.
- `t3-cr-state.sh` has more than 6300 lines and is far above the size guideline. New logic belongs in a small separate module if it is more than a few lines.
- `test-t3-cr-state.sh` asserts several rubric phrases, among them "MUST satisfy BOTH", "if a finding fails ANY requirement of a level, downgrade it" and "fail-closed/zero-wrong-write edge cases recoverable by retry".

### Test files can contain real defects
A finding in a test file is not automatically harmless. An earlier task in this repository fixed tests that wrote synthetic records into the user's real observation store. Such a finding shows real damage outside the test, so it is not "test-only" in the sense of this task. The location alone does not prove that a finding is test-only.

### Workflow documents
- `t3-workflow/references/policy.md` defines Direct, Standard, Deep and Critical and the safety floors. Auto evaluates in shadow only.
- `t3-workflow/references/test-scope.md` assigns `unit` to Blue, `integration` to Red and `special` to required real-environment checks. It says nothing about UI polish, pixel sampling, mutation proof or obsolete tests.
- `t3-workflow/skills/t3-tdd-adversarial/SKILL.md` allows `single-track` with `tddExemptReason` for "pure visual UI polish". It requires per-ID Red-to-Green for TDD tasks and never uses the word mutation. Mutation cycles are worker habit and reviewer demand, so the exemption must also reach the reviewer prompt or its protocol.
- `coordinator-templates.md` B3 describes the CR tiers. `t3-branch-coordinator/SKILL.md` Step 2.3 selects tiers without criteria for UI polish.
- The visual gate (`references/visual-gate.md`) applies only if the card names it. It uses captures of the real app and an independent judge, and has no pixel comparison. UI polish without a locked design uses screenshots of the real app as evidence and does not switch the gate on.
- Planning inputs for Stage 1 and 2 are `t3-tri-plan/references/plan-protocol.md`, `blind-design-prompt.md`, `design-review-prompt.md`, `t3-workflow/references/stage2.md`, `requirement-interview.md` and the TDD skill. `plan-protocol.md` Phase 0 already asks for "intentionally retired business behavior".

### Parallel work
- The bridge branch `feat/yoyo-native-ui-bridge` is not merged. It owns `t3-workflow/nativebridge/`, `scripts/t3-native-bridge.py`, `references/native-ui-bridge.md`, `tests/native_bridge_support.py`, `tests/test_native_bridge_*.py` and its Trellis task directory. This task must not create or change any of them.
- The bridge branch also edits single lines of shared files. Two of them, `coordinator-templates.md` (C2) and `t3-branch-coordinator/SKILL.md` (Step 4 and Kerrigan item 6), are named by locked decision 2 of this task. Reading used here: "owned" means the files that the bridge introduces. The two named files get small additions in sections that the bridge does not touch.
- Other shared files that the bridge edits (`CLAUDE.md`, root READMEs, `docs/agent-architecture.md`, `t3-workflow/README*.md`, `t3-workflow/.codex-plugin/plugin.json`, `scripts/install-skills.sh`, `references/communication.md`, `tests/test_install.py`, `tests/test_observation_isolation.py`) are changed only if a requirement below cannot be met without it, and then with a minimal hunk away from the bridge's hunks. Prefer extending an existing test file over a new Python test file in `t3-workflow/tests`, because a new one needs an entry in `test_observation_isolation.py`.
- `feat/machine-wip-cap-scheduler` started from the same baseline and has no commits yet.

## Requirements

### R1 Tier-aware rubric
1. Each reviewer prompt states the effective CR tier and gives exactly the test-only rule for that tier. This holds for every purpose and mode, including step-back, confirmation and post-rebase confirmation.
2. "narrow-env test-only assumptions" is no longer an example of P2 in any prompt, protocol or README, in either language.
3. In every tier, a P1 or P2 must name a concrete defect in production code. In `standard` and `high-risk`, a P2 may instead name a real, unverified core behavior: which business or data-safety behavior is unverified, and why the existing tests would miss a regression. Such a gap fits P2, not P1, because the P1 dual bar still applies. In `ui-light` there is no such alternative.
4. In every tier, assertion strictness, test style, missing synthetic edge tests, missing mutation proof and assumptions about narrow test environments, without a production defect, are P3.
5. The prompt tells reviewers not to request host-rendered pixel-sampling harnesses or mutation cycles for UI polish, and to report obsolete layout or snapshot tests that remain after a UI feature was removed or redesigned. Such a leftover is P3 unless it hides a production defect.
6. P0 and P1 definitions, the dual bar and the proportionality rule keep their strength. A test that damages real data or systems is judged by that damage, in every tier.
7. The rubric applies to small-direct work whenever an independent review of it takes place. The documents say which CR tier such a review uses.

### R2 Deterministic guard
1. In a `ui-light` round, a P2 that concerns only test files and shows no production defect does not make the round dirty with `CR_LOOP_SKIP_P3=1`. It triggers no 4r pause, step-back, reopen breaker or stop. This must not depend only on the reviewer following the prompt.
2. The guard never changes a P0 or P1. If a round contains any P0 or P1, it changes nothing in that round. It never raises a severity and never removes a finding.
3. The guard acts only on positive evidence. Missing, mixed, malformed or ambiguous evidence, including any production path in the finding, leaves the reviewer's severity unchanged.
4. In `standard` and `high-risk`, the engine must not lower a finding from its location alone, because it cannot distinguish a style remark from a real coverage gap there.
5. Each reclassification is visible: original severity, effective severity, class ID and rule appear in the durable records and in the output of `finish`. The reviewer's original reply stays byte-identical.
6. Replay, crash recovery and retry of `finish` give the same result as the first run, even if the tier, environment or config changed after `prepare`.
7. Repeated or reopened classes are counted by their effective severity. A later finding of the same class with production evidence blocks as usual.

### R3 Compatibility
1. All existing CLI flags, output keys, exit codes, state files and ledgers keep their meaning. New output keys are additive. Ledgers written before the change remain readable, and an older engine can read a new ledger.
2. `CR_LOOP_SKIP_P3=0` still makes every P3 blocking, including a reclassified one.
3. Reviewer replies in the present format stay valid, including replies to prompts that an older version prepared. A round opened by an older version finishes under the rules it was opened with.
4. The council merge, `--dismissed-findings`, `downgrade-p1`, `accept-risk`, `adjudicate-scope`, contribution records and round reports keep working with reclassified findings.
5. `clean_streak`, routine closure and `mark-converged` treat a round with only reclassified findings as they treat any `p3-only` round.

### R4 Risk-tiered testing rules
1. One authoritative section defines the two classes and their tests. The other documents point to it and add only what their reader must do. `test-scope.md` is the natural owner.
2. Core domains (DB, sync, auth, recurrence, persistence, concurrency, local APIs) keep full Red/Blue contract tests and fail-first or mutation proof. A change that touches both a core domain and UI follows the core rule for the core part.
3. UI polish means styling, animation, color, copy and localized layout without a change of state, data or contract. It gets pure-function unit tests where there is logic worth testing, plus screenshots or interaction evidence from the real app, or the visual gate if the card names it. It needs no mutation cycle. Writing a host-rendered pixel-sampling harness only to satisfy a review is forbidden.
4. Existing pixel or snapshot infrastructure of a target repository that the repository itself requires stays valid. The rule stops new harnesses that exist only for review.
5. Routing guidance tells the coordinator when UI polish goes to Direct, when to `single-track` or Standard with CR tier `ui-light`, and when it must not. It keeps the explicit user choice, the safety floors and shadow-only Auto.
6. The exemption is recorded where the workflow already records it (`tddExemptReason`). No new state field.

### R5 Obsolete UI test pruning
1. Planning: a task that removes or redesigns a UI feature lists the layout, pixel and snapshot tests of the old UI, and says for each whether it is removed, rewritten or kept, with the reason.
2. Implementation: the worker removes the obsolete tests in the same change. Tests of retained behavior are never removed under this rule. Ownership rules for Red and Blue files still apply.
3. Review: the CR protocol has a checklist item for it, and the prompt carries it (R1.5).

### R6 Verification and documentation
1. New behavior is covered by automated tests that fail before the change for the intended reason. Tests check observable engine behavior. Do not add long tests that only search documents for phrases.
2. Bilingual READMEs change only where the described contract changes, and both languages stay aligned. Versions follow the practice of the plugin.
3. The change must follow its own rule: no synthetic harness, no needless new abstraction.

## Acceptance criteria

- **AC1** Prompts prepared under `ui-light`, `standard` and `high-risk` differ in the test-only rule as R1 requires, in full, incremental, step-back and confirmation rounds. The old P2 phrase is gone.
- **AC2** `ui-light`, `CR_LOOP_SKIP_P3=1`, one reviewer, one P2 with only test paths and no production defect: `finish` returns `p3-only`, no `RISK_PROMPT_MANDATORY=1`, no dirty increment, and the normal flow converges.
- **AC3** The same finding from a council with several reviewers converges in the same way, through the normal merge.
- **AC4** `ui-light` with a P2 that names a production path, a mixed finding or unclear evidence: `dirty`, as before.
- **AC5** Any P0 or P1, also in a test path, blocks in every tier. No other finding in that round is reclassified.
- **AC6** `standard` and `high-risk`: a P2 about a missing core regression test blocks. The prompt sends formal test remarks to P3, and a P3 filed by the reviewer stays non-blocking.
- **AC7** `CR_LOOP_SKIP_P3=0`: a reclassified finding blocks as a P3.
- **AC8** Original and effective severity are recorded and shown. Replayed or interrupted `finish`, and a changed tier between `prepare` and `finish`, do not change the result.
- **AC9** A round prepared by the previous version, without any new metadata, finishes exactly as before.
- **AC10** Contribution records and the round report accept a round with a reclassified finding and show the right severities.
- **AC11** The testing rules, routing guidance and pruning rules are in the documents named in the locked decisions, with one authoritative definition and working links.
- **AC12** All suites of t3-cr-loop and t3-workflow listed in `CLAUDE.md` pass on the final commit, as do the three `install-skills.sh --check` runs against a temporary target. Any new test file is classified in the isolation guard.

## Behavior inventory

| Behavior | Status | Observable | Owner | Coverage |
| --- | --- | --- | --- | --- |
| Tier-specific test-only rule in the prompt | New | `prompt.md` | t3-cr-loop | AC1 |
| Guard for test-only P2 in `ui-light` | New | `finish` output, ledger, state | t3-cr-loop | AC2 to AC5, AC7, AC8 |
| P2 for narrow-env test-only assumptions | Retired on purpose | Prompt and documents | t3-cr-loop | AC1 |
| P0 and P1 gates, 4r, step-back, stop, 4d, late P1 appeal | Retained | Existing suites | t3-cr-loop | AC5, AC12 |
| `CR_LOOP_SKIP_P3` in both values | Retained | Verdict | t3-cr-loop | AC2, AC7 |
| Old rounds, ledgers and replies | Retained | `finish` of an old round | t3-cr-loop | AC9 |
| Contributions and reports | Retained, extended | Observer events, report | t3-cr-loop | AC10 |
| Testing rules by risk, routing, pruning | New guidance | Documents and prompt | t3-workflow, t3-tri-plan, t3-cr-loop | AC11 |
| Red/Blue proof for core domains | Retained | TDD skill | t3-workflow | AC11 |

## Design questions for the planners

These are technical and need no user decision.

1. What counts as positive evidence that a finding is test-only, given the closed reply format, old replies and the many test layouts of target repositories? Compare path evidence, an optional reviewer declaration and a combination of both, and say how each fails.
2. Where does the reclassification happen, so that the merge check, ledger, observer, report, replay and old rounds stay consistent with the least new code?
3. How does the effective tier of a round stay fixed between `prepare` and `finish`?
4. Which few documents need text, and which only a link?
