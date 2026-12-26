# Implementation Plan: Coordinator Cleanup Evidence, Listing Scope and Settled-Task Leftovers

Read `prd.md` first, then `design.md`. The design is the contract. If the code or the host contradicts it, stop and report. Do not adapt silently. Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

## Status

- **Design review.** Closed by user decision after round 6. The guard tests for D4, D7 and D15 and the checks D11 and D14 are mandatory failing-first tests in Stage 2. The Stage 3 code review checks the real code.
- **Not reviewed.** The last fixes for D7 (design 3.3, a run confirmed before the upgrade) and D15 (design 5.1 and 5.3, receipt content and closed groups) had no independent review. Write their guard tests before the code that depends on them. If one shows that the design is wrong, stop and report for a design correction.
- **Tests so far.** None were run in Stage 1. Step 1 records the baseline.

## Ground rules

- Python 3 standard library only. Run Python with `python3 -B`. No new dependency.
- Use synthetic data only. Never copy real group records, their IDs or their texts into the repository.
- Tests use temporary repositories and state directories and the existing fixtures. They never read or change real groups, sessions or threads. Concurrency tests use real processes and barriers, never sleeps.
- New production files stay below 500 lines. `retirement/preflight.py` (485) and `retirement/execute.py` (459) are close to it: qualification goes to `retirement/settled.py`. If `retirement/evidence.py` (423) would pass 500 lines, move the listing requests and page rules to `retirement/listings.py`. Do not refactor the files of `communication/` that are already longer.
- No JSON schema, CLI option, blocker code or subject form changes. No record is migrated.
- Existing assertions stay unchanged, except the eight in the two tables below. If another one fails, fix the code.
- Do not change the plugin version. Earlier fixes in `retirement/` did not change it either.

## Test ownership

| Owner | Files |
| --- | --- |
| Red, business tests through the public CLIs | `tests/test_retirement_blockers.py` (new; AC1 to AC4, AC6, AC7, R7, D7, D8, D13, D15) and `tests/test_settlement.py` (new; AC5, B11, B12, D4, D6, D11, D14) |
| Red, fixtures, frozen with the contract | `tests/retirement_support.py` (ordinal offset with default zero, answers for `active_children`) and `tests/cross_repo_support.py` if needed |
| Red, changed expectations | The first five rows below, nothing else in these files |
| Host, changed expectations | The three rows of the user decision in Stage 2 |
| Blue, unit tests | `tests/test_settlement_unit.py` and `tests/test_retirement_listing_unit.py` (both new) |

**Existing expectations that change**

| Test | Change | Reason |
| --- | --- | --- |
| `test_retirement_plan_unit.py:343` | `runCount=0` below the ordinal is valid; negative and boolean cases replace it | Decision 1 |
| `test_retirement_plan_unit.py:267` | The listing subject is the project | Decision 2 |
| `test_retirement_plan_unit.py:252-253` | The request kinds include `active_children` | Decision 2 through R2 |
| `test_retirement_flow.py:140` | `notChecked` has the additional entry | Decision 2 through R2 |
| `test_retirement_plan_unit.py:799-808` | The exact set has the additional text `idle_children` | Decision 2 through R2 |

**Three more, by user decision in Stage 2** (request `6de672c5`): the approved R7 stands, and these tests expected the opposite.

| Test | Change | Reason |
| --- | --- | --- |
| `test_sidebar.py` `test_D2_open_notify_decision_blocks_dispatcher_and_tidy` | The question is asked after the settlement. All assertions stay | Decision 3: a settlement closes the earlier questions of its task |
| `test_retirement_recovery.py` `test_new_decision_after_submit_prevents_archive_after_cleanup` | The question is asked after the cleanup and still stops the run. All assertions stay. The new `test_decision_during_cleanup_is_closed_by_its_settlement_and_the_run_finishes` covers the earlier moment | R7, design 6 |
| `test_retirement_unit.py` `test_a_decision_during_the_cleanup` | The question is closed and the run goes on. The new `test_an_open_decision_after_the_cleanup` keeps the old assertions | R7, design 6 |

Accepted risk: a question asked in this short window is never answered. The Dispatcher reports its ID as closed, and the audit record stays.

The tests that design section 9 lists as "must pass unchanged" are frozen.

## Steps

Each step starts with its failing tests and is its own commit. Steps 2 to 4 are independent of steps 5 to 8. Step 6 needs step 5, and step 7 needs its closing command ID.

### Step 1. Red contract tests and fixtures
- [ ] Run the suites of step 9 on the unmodified code and record the result.
- [ ] Add the fixture support, both Red files and the changed expectations.
- [ ] Record for each acceptance ID and each guard test that it fails because the behavior is missing, not because of a setup error. Negative controls that must already pass are marked as such.

### Step 2. Run counts (design 2)
- [ ] Remove the comparison in `retirement/evidence.py`. Add the note `lost_message_not_checked`.
- **Check:** AC1, AC2.

### Step 3. Page rules (design 3.5)
- [ ] Offset chain, terminal page and differing totals, still with the `*` subject.
- **Check:** AC4, guard test of I-10.

### Step 4. Projects, children and disclosure (design 3.1 to 3.4)
- [ ] Recorded projects in `retirement/scope.py`, thread reads before listings, merged rows in `retirement/facts.py`, and one request function for `collect` and `load_unit`.
- [ ] `active_children` and `idle_children`.
- [ ] `plan.disclosed`. An active run without it keeps the `*` listing with the count rule of today.
- **Check:** AC3, guard test of I-11.

### Step 5. Settlement, gates and receipt readers (design 4)
- [ ] `communication/settlement.py`: ownership, candidates, closing, `receipt_state`.
- [ ] The call in `settle_cleanup`, the busy-lock error class in `communication/store.py`, and the delegation of `crossrepo/guard.py` `close_questions`. Add the new error class to the allowlist in `scripts/t3-flow.py`, so that its text stays visible.
- [ ] All readers of 4.4 in the same commit as the writer.
- [ ] The predicate of 4.5 and all its gates: `claim`, `authorize_command`, both `permit` forms, `verify-merge`, `complete` and `freeze-cleanup`. The recovery of an unfinished convergence stays open.
- [ ] Shape check of `supersededReceipts` in `sidebar/records.py`.
- **Check:** AC5, B11, B12, guard tests of I-14, I-5 and I-12 (reconcile), checks D11 and D14.

### Step 6. Preflight, cascade and archive filter (design 5.1, 5.2)
- [ ] `retirement/settled.py`, the decisions, `reaching` in `sidebar/archive.py`, and the filter in `phases.archive_failures`. One commit, because they are only safe together.
- **Check:** AC7, guard test of I-12 (moved HEAD), and I-1, I-8, I-9, first of all a Worker that one accepted and one foreign item reach.

### Step 7. Receipt content and allowed changes (design 5.3, 6)
- [ ] `receipts` with content digests in the confirmed facts. No receipt name in `plan.accepted`.
- [ ] The one allowed decision change in `_group_changes`.
- **Check:** R7, I-15, guard test of I-7, the rows "Receipt content" and "Closed group" of design section 9.

### Step 8. Complete incident (AC6)
- [ ] The synthetic group of design section 9, built through the real writers, retired in one confirmation up to `done`.

### Step 9. Contract, skills and regression (R8, AC8)
- [ ] `references/coordinator-cleanup.md` sections 1 to 5, `references/communication.md`, `references/cross-repo.md`, `references/sidebar.md`, `skills/t3-coordinator-cleanup/SKILL.md` and `skills/t3-branch-dispatcher/SKILL.md`.
- [ ] On the final HEAD, `tests/test_retirement_*.py`, `test_groups.py`, `test_flow.py`, `test_sidebar*.py`, `test_reconcile.py`, `test_drift.py`, `test_cross_repo*.py`, `test_stop_guard.py`, `test_transport.py` and `test_standing*.py`, then every suite in the repository `CLAUDE.md`.

## Acceptance mapping

| Criterion | Red business tests | Blue unit tests | Step |
| --- | --- | --- | --- |
| AC1, AC2 | `test_retirement_blockers`: ordinal 357 and count 354 for each role up to `done`; archive race; unexpected run | Count and ordinal validation | 2 |
| AC3 | `test_retirement_blockers`: exact requests, wrong and moved project, working child in an unlisted project, disclosure | Recorded projects per owned key, merged rows | 4 |
| AC4 | `test_retirement_blockers`: complete chain with drift, each incomplete chain through `collect` and `preflight` | Every row of the page table | 3 |
| AC5 | `test_settlement`: each transport mode, each flow-record state, audit fields, byte-identical receipts, crash and replay | Ownership, candidates, content digest | 5 |
| AC6 | `test_retirement_blockers`: 31 settled tasks in one confirmation | None | 8 |
| AC7 | `test_retirement_blockers`: strict negatives, partial and foreign acceptance; `test_settlement`: gates | `reaching`, qualification | 5, 6 |
| AC8 | All existing suites | None | 9 |
| R7 | `test_retirement_blockers`: closure by the own settlement, every other change | `_group_changes` | 7 |

The required cases of each criterion are in design section 9. All of them are in scope.

**Affected existing behavior:** `group claim`, `permit`, `complete`, `verify-merge`, `freeze-cleanup`, `settle-cleanup` and `reconcile`, drift, board, idle and stop guard for settled tasks, Worker replay, and every `t3-coordinator-cleanup.py` command. Smallest useful check while working: the new files, `test_retirement_*.py`, `test_groups.py`, `test_reconcile.py`, `test_drift.py` and `test_sidebar*.py`.

## Guard tests of the recurring classes

Mandatory and failing first. Each runs through the real CLI.

- [ ] **I-14** (D4): CLI crash recovery: held reconcile.confirm with a committed pendingGroupConvergence, its task settled by a separate cleanup. Claim, permit, authorize, freeze-cleanup and every generic complete status refuse it, preflight does not offer it, and resume-convergence completes it exactly once.
- [ ] **I-12** (D6): Settle a task with an unconsumed publication, then replay its queued wake through group reconcile --receipt-id: duplicate with kind superseded_by_settlement, no milestone, and unchanged group, flow and receipt files.
- [ ] **I-11** (D7): CLI test with a ledger without plan.disclosed: requests ask for *, different totals give evidence_missing that is not final, an idle child with background work in another project is seen, and the run goes through wake_unsent and an archive race unchanged. The next confirmation uses project listings.
- [ ] **I-10** (D8): listing collections with a dropped first, middle, second-to-last page or a page before an empty last page give evidence_missing through collect and preflight
- [ ] **I-5** (D11): settle-cleanup --confirm-organized for a local-v2 task with the flow directory, record or lock file absent, with a held lock and with a damaged record. Every outcome is one atomic replacement or a byte-identical group record, and a replay changes nothing.
- [ ] **I-12** (D13): Settled task with a kept worktree whose HEAD has moved past an unconsumed publication: preflight shows one receipt_unconsumed with the decision acknowledge and no group_drift, in an active and in a closed group.
- [ ] **I-7** (D15): Take the real close-group command from next, replace an accepted publication under the same ID with another HEAD, run the command, and expect late_receipt from the following next and the receipt in a new preflight. Repeat with a new publication for an older commit.

Further D4 cases from earlier rounds stay required: a hold submitted before and after the settlement, of the same and an older epoch, with and without another pending cleanup, after `remote-state`, and before a second `freeze-cleanup`.

## Reviewed implementation checks

Mandatory and failing first. Copied from the review ledger. Do not edit these rows.

- [ ] D11 [SHOULD_FIX] {"entrypoint":"t3-flow.py group settle-cleanup --confirm-organized","expected":"Absent: action `settled`, the command is rejected with superseded_by_settlement, the decision is superseded and nothing is deferred. Damaged: action `settled` with the leftovers reported as deferred. Busy: nonzero exit and a byte-identical group record.","invariant":"The transition to settled closes the leftovers of a local-v2 task that has no flow record. Only a damaged record defers them, and only a busy lock fails without a write.","scenario":"Submit, claim, freeze, bind and receipt a task.settle for a local-v2 task that has no t3-flow-v1 directory, lock or record, with one held command and one open decision of that task. Repeat with a damaged record and with a held task lock."}
- [ ] D14 [SHOULD_FIX] {"entrypoint":"t3-flow.py group settle-cleanup --confirm-organized followed by t3-flow.py group reconcile --receipt-id with a valid run observation","expected":"Reconciliation returns duplicate with kind superseded_by_settlement and leaves the group, flow, and receipt files unchanged. No milestone is emitted.","invariant":"Settlement and direct reconciliation identify an unchanged publication by the same raw sidecar digest regardless of whether reconciliation synthesizes fields in memory.","scenario":"Settle a local-v2 task whose unchanged publication sidecar omits payloadDigest, then replay the queued publication wake through direct reconciliation. Also exercise settlement between the read-only and locked reconciliation checks."}
