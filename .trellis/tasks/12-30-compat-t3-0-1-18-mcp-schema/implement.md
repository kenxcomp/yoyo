# Execution plan: T3 Code compact host responses

Requirements, Locked Decisions, Non-Goals and Remaining Assumptions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-9). The host field tables are in `research/host-schema.md`. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes these sections through `--scope-brief`. Do not ask the locked decisions again. A repository name is resolved as the user decided: aliases that the canonical key proves, and the full project row for every other alias.

`kerrigan-auto-fresh-context` works in parallel on `kerrigan/{replies,inbox,registry,requests,wire}.py`, `tests/test_kerrigan_unit.py` and `tests/test_observation_isolation.py`. Keep changes there small and do not reformat. Rebase before the PR and run the affected suites again.

Accepted limits, which are not reopened:

- A damaged payload that equals a valid compact payload cannot be recognized. The fresh read before an archive stays the independent gate.
- A thread that an old import settled without a time looks unsettled in a compact row (PRD F4). `tidy` can offer a move or pin for it, never an archive.
- A remote whose name is spelled with escapes can add its decoded name as one more candidate. The user confirms every name match.

## Stop conditions

Stop and report `blocked-replan-required` through the result channel if:

- a live 0.1.18 answer contradicts a table in `research/host-schema.md` that the design uses;
- a guard below cannot be made green as the design describes. Do not weaken the test;
- a change to a frozen schema, to envelope version 1 beyond the optional `refusedThreads` and `archived`, or to the meaning of an existing command or option becomes necessary.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Host, before the fork | `tests/sidebar_support.py`, the "conflicting row" in `tests/test_sidebar.py`, `Evidence.first` in `tests/test_lead_rotate_unit.py` | Fixture completion only: `settledAt` derived from `settled` on output, a matching null time, `sourceThreadId`. The suites stay green on the baseline code |
| Red | `tests/host_compat_support.py` (literal full and compact samples), `tests/test_host_compat_projects.py`, `tests/test_host_compat_messages.py`, `tests/test_host_compat_sidebar.py`, `tests/test_host_compat_retirement.py`, `tests/test_host_compat_readers.py` | Business tests through the real scripts and existing entry points, under a temporary `HOME`, `T3_AUTONOMOUS_STATE_DIR` and `T3_KERRIGAN_STATE_DIR` |
| Blue | `communication/host_response.py`, the consumers in steps 3 to 6, `scripts/install-skills.sh`, `tests/test_host_response_unit.py`, the guard tests and changed expectations in existing test files, `tests/test_install.py`, the entries in `tests/test_observation_isolation.py`, the references of step 7 | Implementation, unit tests, documentation |

The lists do not overlap. The host adds the isolation entries of the Red files when it integrates both sides. Samples are synthetic, in the live shape, without private IDs, titles or paths. No production flag or bypass is added for tests.

## Steps

1. **Freeze the contract.** Fix the test IDs, reason codes and output keys in the TDD contract. Commit the fixture completion. Record the baseline of the affected suites. Red writes the tests. Behavior that is kept is recorded as preserved, never as Red.
2. **Decoder.** `communication/host_response.py` with projects, listing rows, read headers and items, the two marker tables, and no I/O. Unit tests for I-1 to I-5. Register it in `scripts/install-skills.sh` and `tests/test_install.py`.
   Check: `python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_host_response_unit.py'`, `-p 'test_install.py'`, `-p 'test_observation_isolation.py'`.
3. **Projects and names.** `crossrepo/host.py` (`_read_pages`, `projects` with `read` entries, `Selection` with open candidates), and the `evidence_required` stop in `kerrigan/requests.py` (AC1, I-8).
   Check: `test_cross_repo*.py`, `test_kerrigan*.py`, `test_peer_inquiry*.py`, `test_native_bridge*.py`.
4. **Messages and headers.** `retirement/messages.py`, `communication/lead_evidence.py`, `communication/lead_turns.py`, `crossrepo/guard.py`, `retirement/evidence.py`, `kerrigan/replies.py`, `inquiry/{answering,asking,gates,peers}.py`, `wip/evidence.py`, `autonomous/pr_evidence.py`, `sidebar/observations.read_thread` and `sidebar/archive.py` (AC2, AC7, AC8). The launch check sits in `launched_thread`, the binding check in `guard._check_binding`. `messages.marked_runs` does not change.
   Check: `test_retirement*.py`, `test_lead_*.py`, `test_wip_unit.py`, `test_cross_repo*.py`, `test_peer_inquiry*.py`, `test_kerrigan*.py`.
5. **Listings and sidebar.** `sidebar/{observations,placement,archive,tidy}.py` and `scripts/t3-sidebar.py`: canonical rows with `archived`, `refusedThreads`, refusal before usability in `lookup`, refused IDs in `tidy` and in `coverage`, `latest_run_unproven`, `already_archived` (AC3, AC9, I-6, I-9).
   Check: `test_sidebar*.py`.
6. **Other listing consumers.** `retirement/{listings,facts}.py`, `Answers.listed` and the pin step of `communication/lead_followup.py`, and `Evidence.rows` of inquiry (AC4, AC5, AC6). Steps 5 and 6 belong together, because retirement and lead follow-up use the sidebar row.
   Check: `test_retirement*.py`, `test_lead_rotate*.py`, `test_peer_inquiry*.py`.
7. **Documents.** `references/cross-repo.md` (`read` entries, one repeated read, then selection by ID, path or title), `references/sidebar.md` (accepted omissions, `latest_run_unproven`, `refusedThreads`, the three ways for a settled Worker, the F4 limit), `references/coordinator-cleanup.md` (hidden groups), `references/kerrigan.md` and `references/peer-inquiry.md` where they name required fields.
8. **Audit and verify** on the final commit. Search for remaining raw reads of the affected fields (R1), check file sizes (R9), and run the scope below.

Step 2 comes first. Steps 3 and 4 are independent after it. Step 6 needs step 5.

## Test and acceptance mapping

The case list of each criterion is in the acceptance table of `design.md`. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1 | `test_host_compat_projects.py`: `discover`, `resolve`, Kerrigan `start` and `request`, inquiry, native bridge | `test_host_response_unit.py`, `test_cross_repo_unit.py` |
| AC2 | `test_host_compat_messages.py`: `reply`, `request`, `dismiss`, retirement confirmation, inquiry answer and collection, lead `accept`, Worker binding | `test_host_response_unit.py`, `test_lead_rotate_unit.py` |
| AC3, AC9 | `test_host_compat_sidebar.py`: envelope, `place`, `pin`, `tidy`, `archive-worker` | `test_sidebar_unit.py`, `test_sidebar_tidy.py` |
| AC4 | `test_host_compat_retirement.py`: preflight to completion, `ungroup-worker`, outstanding step | `test_retirement_unit.py` |
| AC5, AC6 | `test_host_compat_readers.py`: inquiry release, lead follow-up | `test_peer_inquiry_unit.py`, `test_lead_rotate_unit.py` |
| AC7, AC8 | `test_host_compat_readers.py`: reduced headers, multi-page Worker binding, contradictions, WIP idle | `test_host_response_unit.py`, `test_wip_unit.py` unchanged |
| AC10 | | All suites below, changed expectations as listed |
| AC11 | Red-to-Green record for each ID | Fixture audit in the TDD record |

Changed existing expectations, and no others:

- `tests/test_cross_repo_unit.py`, `test_every_project_field_is_checked`: a project row without `archivedAt` or `deletedAt` is accepted.
- `tests/test_cross_repo_unit.py`, cut-text cases with a deleted flag: an omitted `textTruncated` without an offset means a complete text. Invalid flags and an offset still mean a cut text.

Completed fixtures are the three edits of the host row above. A fourth one was needed during the final runs: `tests/retirement_support.py` now answers the `active_children` request, which uses `allProjects`, with a null page project, as the host does. If the first run of the suites shows another partial fixture, complete it only with fields that the host always sends, add it to this list, and never relax a gate for it.

Affected behavior that is kept: results for full 0.1.17 and CLI payloads, `archive-worker` with its run and count predicate, group confirmation and coverage, `ungroup-worker`, human-quote checks, strict confirmation, epoch fencing, retirement codes and digests, recovery after an archive, the WIP reader, and the native bridge input.

## Mandatory guards

The user closed the design review with these obligations. No reviewer has checked the last correction of D6, so its guard comes first. Each test must exist, must fail without the rule, and must be green before Stage 2 ends. A guard for behavior that is kept is recorded as preserved.

| Class | Invariant | Guard test |
| --- | --- | --- |
| D6 | I-9 | tests/test_sidebar_unit.py and tests/test_sidebar_tidy.py: each invalid file form blocks place, pin, tidy and archive-worker alone and beside a usable file in both orders, and a refused-only thread is skipped by tidy and voids a group confirmation despite another complete envelope |
| D1 | I-8 | tests/test_cross_repo_unit.py: a matching title beside a reduced row stays evidence_required after a read with a null identity and becomes ambiguous after a usable one, for a URL and for an escaped name, through resolve, discover and Kerrigan |
| D4 | I-6 | tests/test_sidebar_unit.py: paired full and compact tidy plans, and a settled Worker alone in a manual group that compact evidence never moves or archives |
| D7 | I-5 | tests/test_lead_rotate_unit.py: paired full and compact launch items, and refusal of a foreign, inherited or deleted source |
| D2 | I-1 | tests/test_host_response_unit.py: each surviving full-form marker alone, for rows and for items, keeps the missing fields unknown, paired with a literal compact sample |
| D5 | I-3 | tests/test_sidebar_unit.py: a row that shows an archive gets already_archived from place, pin and archive-worker and is absent from tidy, and an older envelope without the field causes no conflict |
| D8 | I-4 | tests/test_peer_inquiry_unit.py: gates refuse a negative count, a non-text worktree and a reduced header, and the existing cases without a thread ID stay green |
| D9 | I-6 | tests/test_sidebar_unit.py: a cleaned unarchived Worker with a higher run count and a matching latest run keeps today's archive decision |

D3 has no recurring guard. AC4 covers it: a thread with hidden membership before the plan and during the outstanding step never leads to an `ungroup` call. I-2 is covered by the project conflict and page tests of AC1 and AC3. I-7 is covered by the envelope and digest tests of AC3 and AC4.

## Implementation checks from the design review

The row is copied from the review ledger and is frozen. Leave it open until its evidence exists.

- [x] D7 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_lead_rotate_unit.py' (lead_evidence.launched_thread through class Evidence)","expected":"The complete full-form item and the compact item are accepted. The foreign, inherited and damaged full-form items are refused with a lead-rotate refusal code. The existing refusal cases keep their codes, and test_wip_unit.py test_pages stays green without edits.","invariant":"A launch message proves the handoff only when its visibility is local and its sourceThreadId is the launched thread. A full-form item without sourceThreadId gets no default. Every real full-form item carries the field.","scenario":"Run the existing acceptance case with the launch item completed by sourceThreadId equal to the new thread. Repeat it with a literal compact item that omits visibility, sourceThreadId and textTruncated, with a foreign sourceThreadId, with inherited visibility, and with a full-form item whose sourceThreadId was deleted."}

## Verification scope

During the work run the suites of the touched modules. On the final commit run from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
python3 -B -m unittest discover -s plugins/t3-workflow/observability
python3 -B -m unittest discover -s plugins/t3-workflow/retry
python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks
node --test plugins/t3-workflow/tests/test_autonomous_panel_web.mjs
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
bash plugins/t3-workflow/scripts/test-t3-handoff.sh
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py test_host_response_unit test_host_compat_projects test_host_compat_messages test_host_compat_sidebar test_host_compat_retirement test_host_compat_readers
```

Run `install-skills.sh` with `--target` on a temporary directory, then `--check` and `--uninstall` with the same target. Do not touch the active skills.

## Rollback

Revert the merge. No stored record changes incompatibly. Collect full sidebar listings again before the earlier plugin uses them.
