# Coordinator Hub: implementation plan

The contract is `design.md`, and the scope is `prd.md`. The Locked Decisions, Non-Goals and Remaining Assumptions in `prd.md` are fixed by the user. Paths are relative to `plugins/t3-workflow/` unless stated otherwise.

## Rules for the implementer

- Change no existing Python module. A need to do so is a design question for the Coordinator.
- Use invented repository names in tests, fixtures, screenshots and documents. This repository is public.
- Build fixtures with the real writers in `communication/` and real temporary Git repositories. Edit a written record by hand only to damage it.
- Do not copy a rule from memory. Read the function that `design.md` names, and call it if it is pure.
- Never scan the real records of this machine in a test.

## Red and Blue ownership

- **Red** owns business tests through the entry points `t3-coordinator-hub.py digest`, `pending`, `open`, `open-external` and `GET /api/state`: `tests/test_coordinator_hub.py` and `tests/test_coordinator_hub_web.mjs`.
- **Blue** owns the runtime files and the unit tests of the pure modules: `tests/test_coordinator_hub_rules.py`.

## Steps

### 1. Freeze the contract

- [ ] Write the input shape, the view model of section 7, the exclusion table, both problem tables and the example table of section 10 as test data.
- [ ] Write the fixture builders for stale, live and damaged records.
- [ ] Red writes failing tests from the table in `design.md` section 14.
- [ ] **Required by the user before any runtime code:** failing tests for the last fixes of the design review, which no reviewer has checked: D1, D8, D14, D20 and D21, and for the check D5. The scenarios are in the two sections about the design review below and in section 14. Build the records with the real writers. Blue may write these when they test a pure module, but they must exist and fail before that module exists.

Verify: the new tests fail because the modules are missing, not because of a fixture error.

### 2. Pure rules

- [ ] `inputs.py`: one size check for the raw and the re-serialized form.
- [ ] `pending.py`: the exclusion rows, the live gate and the order.
- [ ] `health.py`: one rule for each table row, on checked values only.
- [ ] `view.py`: row state, representative task, links, text keys and screening.

Verify: `python3 -B plugins/t3-workflow/tests/test_coordinator_hub_rules.py` (A4, A5, A6).

### 3. Repository child

- [ ] `repository.py`: checks at the boundary, group lines before health lines, one Git call for the basic facts and one for each worktree.
- [ ] Prove A3 with the snapshot, the audit hook and a concurrent writer.

### 4. Parent scan

- [ ] `scan.py`: children, aliases, deadlines, coverage, single flight and `close()`.
- [ ] Measure the limits with a realistic number of temporary repositories and record the numbers in `references/coordinator-hub.md`.

Verify: A1, A2 and the process tests of section 14.

### 5. CLI and digest

- [ ] `markdown.py` and the commands `pending` and `digest`.
- [ ] Check one digest with sample data in T3's chat.

Verify: A10. This is the first usable delivery, because it serves iOS.

### 6. Panel server

- [ ] `panel.py` with `serve`, `open` and `open-external`.

Verify: A7 and A8, then the webpanel, loopback and autonomous panel suites.

### 7. Page

- [ ] Port the approved mockup in `.trellis/tasks/12-25-coordinator-hub/research/approved-coordinator-hub-ui.html`. Remove the preview strip. Apply the listed differences of section 9 only.

Verify: `node --test plugins/t3-workflow/tests/test_coordinator_hub_web.mjs` (A9), then side-by-side screenshots in light and dark at desktop, 728 px and 520 px (A11). This step can run beside steps 3 to 6.

### 8. Deep link

- [ ] Click a `t3-thread://` link in T3's Browser and record the result (A12). The skill text must match it.

### 9. Skill, installer and documents

- [ ] Add the skill, the reference, the installer entries, the README rows and counts, the `CLAUDE.md` test command and the Coordinator pointer.
- [ ] Rebase on the target branch first, because `feat/coordinator-cleanup-skill` can change the same lists and counts.

Verify: `tests/test_install.py`, then install, check, a missing resource and uninstall with a temporary `--target`.

### 10. Final verification on a clean HEAD

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/retry
node --test plugins/t3-workflow/tests/test_coordinator_hub_web.mjs
node --test plugins/t3-workflow/tests/test_autonomous_panel_web.mjs
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
```

## Acceptance mapping

| Acceptance | Steps | Test |
| --- | --- | --- |
| Criterion 1: A1, A2, A3 | 3, 4 | `test_coordinator_hub.py` |
| Criterion 1: A4, A5, A6 | 2 | `test_coordinator_hub_rules.py`, and one case each through `digest` |
| Criterion 1: A7, A8 | 6 | `test_coordinator_hub.py` |
| Criterion 1: A10 | 5 | `test_coordinator_hub.py` |
| Criterion 2: A9, A11 | 7 | `test_coordinator_hub_web.mjs`, screenshots |
| A12 | 8 | Recorded evidence in `references/coordinator-hub.md` |
| Criterion 3 | 9, 10 | `test_install.py` and the existing suites |

Existing behavior that can be affected: only the installer lists and the documents. The sidebar, groups, drift, webpanel and install suites must pass unchanged, except for the new entries in `test_install.py`.

## Checks moved from the design review

The rules are settled. These rows need proof by a test. Keep them verbatim.

- [ ] D5 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE","expected":"Exit code 0. The healthy group's decision and progress row appear with their normal state, and the output has exactly one partial notice for the repository.","invariant":"I-8: damage in one record adds a calm notice and never hides healthy data.","scenario":"One repository has two active groups. The first by file name has a pending lead outbox item without outboxId, and in a second run a notifications value that is a list. The second group is healthy and has a pending decision."}
- [ ] D5 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE and authenticated GET /api/state","expected":"Both outputs retain the healthy questions and the old outbox problem, show one partial notice for the affected repository, and show neither a false convergence exclusion nor a false conflict.","invariant":"I-3 and I-8 require damaged evidence to prove neither a decision exclusion nor a definite problem, and healthy facts remain visible.","scenario":"Replace each named nested field in turn after creating valid records with the real writers. Include an independent old outbox item and valid questions in the same and next groups."}
- [ ] D5 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE and authenticated GET /api/state","expected":"Both outputs preserve the healthy questions and independent outbox problem with one partial notice. The damaged convergence does not hide a question, and damaged receipt or acknowledgment evidence does not establish a definitive wake state.","invariant":"I-3 and I-8 require that damaged evidence cannot prove a decision exclusion or definite problem and that unrelated facts remain visible.","scenario":"Create real records, then corrupt one confirmation settlement binding, one cleanup receipt status or source, or one wake acknowledgment tuple field at a time. Include an independent old outbox problem and healthy questions in the same and next groups."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE","expected":"The Coordinator is abnormal with the Stop marker sentence, and compute_group_drift reports stop_breaker_tripped for the same records. After a new non-rejected receipt for that stage and HEAD is published, the marker problem is gone in both.","invariant":"I-12: the stop_breaker_tripped row agrees with drift.py except for the listed differences, and a rejected receipt never proves that a milestone was reported.","scenario":"A local-v2 Worker is at stage2-calibrated. Its only receipt at the current HEAD is in rejectedReceipts, and its Stop marker holds milestone:stage2-calibrated:<HEAD> with a recordedAt more than 15 minutes old."}

## Codified invariants and guard tests

- [ ] D1: `I-3`, guard test `tests/test_coordinator_hub_rules.py: a real reconciliation confirmation through predecessor advancement and the two-step cleanup until its rejection is recorded, with a queued and a held answer`
- [ ] D3: `I-12`, guard test `tests/test_coordinator_hub_rules.py: young dispatcher.init, young notification and new PR of a delivered task before and after 15 minutes and after they end`
- [ ] D4: `I-6`, guard test `tests/test_coordinator_hub.py: opened-path audit with a switched, a detached and a foreign-task worktree and a Git directory outside worktrees/`
- [ ] D5: `I-8`, guard test `tests/test_coordinator_hub.py: each damaged item before a healthy item of the same group and before a healthy group`
- [ ] D8: `I-12`, guard test `tests/test_coordinator_hub_rules.py: Stop marker beside rejected, publication and previous-stage receipts, tripped twice, and after a valid discharge; two stops before a cleanup receipt, then the receipt`
- [ ] D12: `I-7`, guard test `tests/test_coordinator_hub.py: SIGTERM and SIGKILL of the server during a hanging fake git leave no process`
- [ ] D14: `I-11`, guard test `tests/test_coordinator_hub.py: table test of the hidden and kept examples in section 10 through the digest, the API and the check of supplied texts`
- [ ] D20: `I-12`, guard test `tests/test_coordinator_hub_rules.py: failed task before and after cleanup, blocked task with a queued answer, and a recovery that fails again while its command is dispatched`
- [ ] D21: `I-12`, guard test `tests/test_coordinator_hub_rules.py: unknown status, kind, refresh and outbox state, event, stage and check state, each with an old timestamp, alone and beside a known problem`

## Evidence from real records

Read-only counts from one machine on 2026-12-25, without names. They support the constants and are not test data.

- 29 open decisions existed. 27 belonged to settled tasks and were older than the settlement. One of these is a live gate, so the Hub would show 3.
- 14 `held` or `reconcile_required` commands existed, all on settled tasks and older than the settlement.
- Of 638 finished commands, half needed about 2 minutes, 90 percent about 5 minutes, and 2 more than 15 minutes.
- 4 settled tasks still had the flow event `blocked`. They must not mark a Coordinator.

## Rollback

Revert the feature commits. On an installed machine, uninstall with the current installer before installing the older version.
