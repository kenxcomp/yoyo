# Execution plan: Pre-PR Visual Fidelity Judge hard gate

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-11, acceptance map in section 13). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim in English. Stage 3 passes those three sections through `--scope-brief`. Anything outside them is a separate task. Do not change `model-settings/`, `kerrigan/`, `buildoutputs/` or the frozen `command`, `event`, `group-command` and `group-notification` schemas.

The Coordinator accepted these limits when it closed the design review. Do not reopen them:

- (a) The optional push hook misses some pushes that start outside a gated worktree and lead into one: more than six nested wrappers, a directory computed at run time, and a selector or second `-C` that leads to a linked worktree. The receipt, final and merge gates still block.
- (b) New grouped launches with a locked design run only on `local-v2`.
- (c) A severe performance regression means at least 25 percent, for unattended waivers only.
- (d) The size is above the PRD target (see Stop conditions).

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/visual_gate_support.py`, `tests/test_visual_gate_flow.py`, `tests/test_visual_gate_push.py`, `tests/test_visual_gate_state.py`, `tests/test_visual_gate_judge.py`, `tests/test_visual_gate_waiver.py`, `tests/test_visual_gate_merge.py`, `tests/test_visual_gate_rollback.py`, `tests/test_routing_diagrams.py` | Business tests through the real scripts, the real hook and real Git repositories with linked worktrees |
| Blue | `visualgate/`, `policy/push_guard.py`, `scripts/t3-visual-gate.py`, all existing production files of design section 11, `communication/groups.py`, `tests/test_visual_gate_unit.py`, `tests/test_install.py`, schemas, references, skills, READMEs, `docs/agent-architecture.md`, SVGs | Implementation, unit tests, documentation |

The lists do not overlap. `communication/groups.py` is not in the list of design section 11, but section 8.2 needs it for `historicalVisualGates[]`. Blue may change `tests/test_install.py` only to add the new runtime files. All other existing tests stay frozen.

Red tests use only commands, exit codes, output keys, reason codes and record shapes. These are frozen in step 1. Barriers use wrappers for `git` on `PATH` or a patch in a child process. Judge replies are fixtures. No production flag is added for tests.

## Steps

Do not release between steps 4 and 9. In that range a requirement exists without all of its enforcement points.

1. Write `references/visual-gate.md` and `references/visual-judge.schema.json`: section shape, plan block, reply, token, marker, statuses, reason codes and commands. Freeze the test IDs in the TDD contract. Record the baseline: benchmark, damaged-state tests, existing launches on other transports with a mockup, and golden output, file opens and process starts of the hook.
2. Red writes the tests. New behavior is Red because the CLI does not exist. Retained behavior is recorded as preserved, never as Red.
3. Blue: the pure modules `contract.py`, `fingerprint.py`, `captures.py` and `judge.py`. In parallel: the state section, `update-visual-gate`, the local rules of design section 2.5 and golden tests.
4. Blue: launch stamps, group entry fields, the marker, `store.peek`, the resolver and evaluator, the CLI and late activation.
5. Blue: readiness, completion, publication, `record-calibration`, the `push` command and the CR final gate.
6. Blue: waiver request and approval, the shared table of recoverable stages, `refusedWaivers[]`, the audit panel and the standing refusals.
7. Blue: the accepted verdict in the publication entries, `historicalVisualGates[]` and the merge check.
8. Blue: the target trace and the push guard.
9. Merge Red first, confirm Red, merge Blue, confirm Green for each ID. Run the cross-gate table and the integration tests of design section 13.
10. Documentation, conditional card text, `status --repo` with the rollback text, both routing SVG pairs, the generated business-flow SVGs, READMEs in both languages, the ADR, the installer list and `tests/test_install.py`.
11. Run the verification below on the final commit.

Steps 6 and 8 can run in parallel after step 5.

## Test and acceptance mapping

The complete case list of each row is in design section 13. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1 | `test_visual_gate_flow.py`, `test_visual_gate_state.py`: golden output for old and ungated tasks | Unit cases of the resolver table |
| AC2 | `test_visual_gate_flow.py`, `test_visual_gate_state.py`, `test_visual_gate_push.py`: activation, loss of state, release | Release rule as a table over marker, stamp, last event, live stage, branch and pushed ref |
| AC3 | `test_visual_gate_flow.py`: one row for each contract source and missing rule | Parser of the plan block |
| AC4 | `test_visual_gate_judge.py`: capture command | PNG and JPEG headers, display scale |
| AC5 | `test_visual_gate_judge.py`: writer and reply refusals | Verdict computation, history limits |
| AC6 | `test_visual_gate_flow.py`: PASS reuse and staleness at each gate | File selection table |
| AC7 | `test_visual_gate_flow.py` (cross-gate table), `test_visual_gate_merge.py` | Reason codes of the evaluator |
| AC8 | `test_visual_gate_push.py` through the real hook | Target trace |
| AC9 to AC11 | `test_visual_gate_waiver.py` through the session script, `group submit`, standing calls and `prepare --resolution` | Regression formula, coverage of findings, panel join |
| AC12 | `test_visual_gate_judge.py`: `UI_A` and `CR_REVIEWER` batch receipts | Empty diff below `model-settings/` |
| AC13 | `test_routing_diagrams.py` | Rendered SVGs inspected by eye, temporary install with `--check` |
| AC14 | Every suite in `CLAUDE.md`, `test_visual_gate_rollback.py` | - |

Affected retained behavior: `init`, `patch`, `reset`, `record-calibration` and `check-stage-ready` for ungated tasks, `result` and its replays, `prepare` and `recover`, `group submit`, `verify-merge`, `group close` and reopening a slot, `verify-final-gate` with and without `t3-workflow`, the test-gate hook, the session script, standing rules and the audit panel.

## Implementation checks from the design review

- [ ] D1 [BLOCKER] {"entrypoint":"scripts/t3-visual-gate.py waiver-request, then scripts/t3-flow.py prepare --resolution","expected":"waiver-request refuses and names the patch to stage3-cr-pr (stage2-implementing for small-direct). After that patch the request, the pause and prepare --resolution succeed, and the approval is stored.","invariant":"I-11: a waiver pause is possible only in a live stage that recover() accepts for the running stage without check_transition().","scenario":"A gated Stage 3 task in stage completed gets a new UI commit, a new capture and a FAIL, and the Worker calls waiver-request. Repeat for a small-direct task in completed."}
- [ ] D11 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-test-gate.py hook, with a Bash PreToolUse payload on stdin","expected":"The number of discover_context calls, file opens and Git processes is not higher than at the baseline (one discovery), and the output is byte-identical. With a marker in r2, both push forms are blocked.","invariant":"I-9: apart from a push below the nesting limit, an ungated command opens no more files and starts no more processes in the hook than at the baseline commit.","scenario":"From an ungated repository r1, run `git --git-dir=<r2>/.git push`, `GIT_DIR=<r2>/.git git push` and `git --git-dir=<r2>/.git status`, once with r2 as a main checkout and once as a linked worktree whose .git is a file."}
- [ ] D20 [SHOULD_FIX] {"entrypoint":"scripts/t3-visual-gate.py status --repo, then scripts/t3-workflow-state.sh reset","expected":"The inventory becomes empty after one pass, the archive exists, and init of the previous script succeeds.","invariant":"After the documented rollback steps, no live state in the repository contains visualGate, and each removed state exists as an archive.","scenario":"A completed gated worktree has another branch checked out. Run the documented steps, then use the previous state script in that worktree."}

Notes on these rows, which are copied unchanged from the ledger:

- D11 was written for an earlier revision. Round 5 removed the nesting exception, so the read budget now has no exception. For r2 as a linked worktree whose `.git` is a file, accepted limit (a) replaces the expected block: the push from the ungated r1 is allowed as today, and the same command from a gated worktree is refused with `push_destination_unresolved`. With r2 as a main checkout both push forms are blocked, as the row says. The byte-identical output and the counts apply to all variants.
- D20 also covers the moved worktree in the guard below.

## Mandatory guards from the design review

The review was closed by the Coordinator after five rounds with `dispose_and_close_review`. The last design revision (D11, D16, D20) had no independent re-review. **These guards are therefore conditions for Stage 2, not suggestions.** If one cannot be made green as the design describes, stop and report plan drift. Do not weaken the test.

- [ ] D1, I-11: test_visual_gate_flow: stop directly after a Stage 3 recalibration, then prepare --resolution
  - Also: every running stage, tier and live stage, where `waiver-request` accepts exactly what `prepare --resolution` can resume.
- [ ] D2, I-2: test_visual_gate_flow: launch queued before and prepared after the upgrade stays ungated
- [ ] D3, I-1: test_visual_gate_flow: raw push between prepare and bind in an existing checkout, and a barrier test that interleaves late activation with each upsert
  - Also: a child push after the parent's state is lost, and a refused activation if a child cannot be marked.
- [ ] D4, I-2: test_visual_gate_push: abandoned ungrouped and force-closed grouped task release other branches after reset, while the old branch stays gated
  - Also: a leftover child stays gated after the host switched its branch, and standalone `cleaned-up` plus `reset` or `init --force` on the same branch keeps the gate.
- [ ] D5, I-1: test_visual_gate_flow: prepare stopped after the marker write and rejected, then record-calibration equals the ungated Stage 3 baseline
- [ ] D6, I-2: test_visual_gate_flow: gated launch refused on each of the three other transports, while commands frozen before the upgrade still run
- [ ] D8, I-6: test_visual_gate_judge: writer refuses a schema-valid PASS from another run
- [ ] D10, I-8: test_visual_gate_push: inherited GIT_DIR, cd X; git push in both directions, and every documented push form with literal values and with variables
- [ ] D11, I-9: test_visual_gate_push: two absolute -C options with different repositories, git status with unchanged output, reads and processes, and a literal push
- [ ] D13, I-7: test_visual_gate_waiver: grouped task.resolve whose decision does not offer the token
- [ ] D14, I-7: test_visual_gate_waiver: genuine source with both quotes but applicability unsupported, ambiguous or missing gives queue-pending
- [ ] D15, I-7: test_visual_gate_waiver: a refused waiver never appears as adopted in report, archive or panel, and a retry keeps its result
- [ ] D16, I-8: test_visual_gate_merge: force-closed group with an open gated PR, same slot opened again, merge without an accepted verdict holds
  - Also: a command in a sibling stream, a configured fork with an equal branch name, a removed publishing remote, a wrong `taskId` with an unreadable owner record, and an unreadable record of an unrelated task.
- [ ] D17, I-6: test_visual_gate_merge: accepted verdict after the worktree was removed, and a later commit that holds
- [ ] D19, I-7: test_visual_gate_waiver: token and bare vw- ID in every dossier string under every registered category
- [ ] D20, I-2: test_visual_gate_rollback: a moved ended worktree is diagnosed, moved back and then archived by the printed command
  - Also: completed, cleaned-up, detached and reused worktrees, each accepted by the previous script afterwards.

Non-recurring classes have no named guard in the ledger and are covered as follows:

- [ ] D7, D9: `test_visual_gate_flow`: a Standard task with a bound contract file, and a contract file with `nonUiPaths`, `fixedSize: false` or an unapproved platform is refused.
- [ ] D12: `test_visual_gate_push`: direct delivery with a stale verdict and without the hook stops before the push.
- [ ] D18: `test_visual_gate_judge`: 65 failed capture sets, then a new correct capture is accepted.

Further invariants: I-3 and I-5 (AC5, AC6), I-4 (`check-stage-ready` called by `consume` under the task lock without `Busy`), I-10 (AC7 with removed worktree).

## Verification

Smallest scope while working: the new test files, then `test_flow.py`, `test_groups.py`, `test_reconcile.py`, `test_test_gate.py`, `test_standing_*`, `test_autonomous_*`, `test-t3-workflow-state.sh` and `test-t3-cr-state.sh`. On the final commit run every command of the Verification section in `CLAUDE.md` from the repository root, without changed assertions.

- [ ] Barrier tests of D3 and D5: 20 passes in a row, stop at the first failure.
- [ ] `git diff` below `model-settings/`, `kerrigan/`, `buildoutputs/` and the four frozen schemas is empty.
- [ ] Python 3.9, Bash 3.2 and core Perl only.
- [ ] Every new production file has fewer than 500 lines. Report new and total lines against the estimate.
- [ ] All changed SVGs rendered and inspected in both languages.
- [ ] `install-skills.sh` with a temporary `--target`, then `--check` and `--uninstall`.
- [ ] One real Judge run on a deliberately broken `1800x1100` screen must return FAIL. If no suitable model is available, report it as not verified.

## Stop conditions

- A guard above contradicts the design: report plan drift.
- The estimate is about 1,340 lines in new files plus about 330 lines in existing files, 1,670 together. The PRD target is 900 to 1,200. Above 1,900 together, stop and report. First cut: merge `captures.py` into `judge.py`.
- A change to a frozen schema, a lock order, an existing output key or the behavior of `recover()` seems necessary: stop and report.
- An ungated task would need an additional file read or process in the hook: stop and report.

## Delivery and rollback

Commit in the order of the steps, with the push guard and the merge check as separate commits. Stage 2 ends after calibration. Stage 3 runs `/t3-cr-loop` with tier `standard` and opens a PR against `main`. No merge and no cleanup without a new authorization. Rollback follows design section 12.
