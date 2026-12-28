# Execution plan: shadow policy coverage, delivery feedback and observation-store isolation

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-7). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `README`, `CLAUDE.md` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim in English. Stage 3 passes those three sections through `--scope-brief`. Anything outside them is a separate task. `kerrigan/`, `buildoutputs/` and the visual-judge files belong to parallel tasks and stay untouched.

The design review was closed by decision after five rounds with design SHA-256 `857f6e27`. The last revision (mixed-version prerequisite of `--apply`, launch evidence for feedback) had no review of its own. Stage 3 reviews these two parts with priority. Two boundaries are accepted: the operator is responsible for the `--apply` prerequisite, and the operator states that a task was delivered.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/test_shadow_policy.py`, `tests/test_delivery_feedback.py`, `tests/test_phantom_cleanup.py`, `tests/test_observation_isolation.py`, `tests/observation_support.py` | Business tests through the real CLIs, real Git repositories and real processes. `test_observation_isolation.py` is the normal-suite guard with its class table. |
| Blue | `policy/shadow.py`, `policy/routing.py`, `policy/dispatch.py`, `policy/preferences.py`, `scripts/t3-flow.py`, `scripts/t3-policy.py`, `scripts/t3-quality.py`, `observability/scope.py`, `observability/cleanup.py`, `observability/store.py`, `observability/quality.py`, `observability/quality_report.py`, `observability/insights.py`, `observability/retention.py`, `references/quality-event.schema.json`, `scripts/install-skills.sh` | Implementation. New modules: `policy/shadow.py`, `observability/scope.py`, `observability/cleanup.py`. |
| Blue | `tests/home_isolation.py`, every existing test, fixture and shell suite that the isolation audit changes, `tests/run_isolation_acceptance.py`, `tests/test_policy.py`, `tests/test_install.py`, `observability/test_quality.py`, `observability/test_insights.py`, `observability/test_contribution_races.py` | Isolation fixes, the full acceptance runner and unit tests |
| Blue | `references/`, `skills/t3-insights/`, `skills/t3-branch-coordinator/`, `skills/t3-branch-dispatcher/`, `README.md`, `README_CN.md`, `CLAUDE.md` | Documentation |

The lists do not overlap. The Host freezes the exact list of audited test files in the TDD contract before the delegation. Blue changes only isolation in existing tests and never an assertion, except the cases in `tests/test_policy.py` that read a comparison from the optional path (design, "Grouped launch policy projection").

Red uses only the frozen interface: command lines, exit codes, reason codes, event fields, the isolation helper name (`tests/home_isolation.py`, `isolate_home`) and the test IDs below. Barriers use test-only patches in a child process. No production flag is added for tests.

## Steps

### Phase A: isolation first

1. Host: write the TDD contract with the frozen interface, reason codes, test IDs and file lists. Record the baseline of each ID. Retained behavior is recorded as preserved, never as Red.
2. Red: the guard with its table, structural check, sentinel run and negative copies. On the baseline it is Red because `test_invocation_error.py` writes to the sentinel store.
3. Blue: `isolate_home`, then the ten files named in PRD locked decision 3, then every other file that the table marks as able to reach a recorder. Start with `test_invocation_error.py`.
4. Blue: the acceptance runner, outside discovery, with bounded parallelism and measured limits per suite. Run it for the override unset and `1`. Record the runtimes. From here on run no suite with the user's real HOME.
5. Checkpoint: guard Green, sentinel store empty. Commit.

### Phase B: policy events

6. Blue: schema fields, the shared order function, the validator inside `quality.normalize()`, replay through `normalize()`, then both readers and the Markdown output. Readers land before the producer.
7. Blue: split the optional path of `configure()`, the launch-specific metrics reading, `policy/shadow.py` and the post-commit call in `t3-flow.py` inside one fail-open boundary.

### Phase C: feedback

8. Blue: `observability/scope.py` (read-only, no writer opened before it answers), then `delivery-feedback` with `created`, `replayed` and `conflict`.
9. Blue: the three report counters.

### Phase D: cleanup

10. Blue: inode check, retry and the per-process budget in `store.directory()`, the same check in `prune()`. Run the contribution race tests at once.
11. Blue: `observability/cleanup.py` with preview only. Prove the signature and all protections in temporary stores.
12. Blue: apply (lock, check, rename, delete, finish). It is written last because it cannot be undone.
13. Merge Red first, confirm Red, merge Blue, confirm Green for each ID. Run `test_cleanup_keeps_concurrent_writers` 20 times in a row.

### Phase E: documents and proof

14. References, skills, READMEs in both languages and the verification list in `CLAUDE.md`. State the `--apply` prerequisite in the help text, the preview and `references/observability.md`.
15. Installer list and `tests/test_install.py`. Remove each new runtime file once from a temporary installation and confirm that the installer check fails.
16. Run the verification below on the final commit.

## Test and acceptance mapping

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1 | `test_shadow_policy.py`: `test_every_brief_shape_stores_one_event` through real `group submit`, claim and `prepare` for risk and reviewers, risk only and neither, for tier unset, `auto` and explicit, shadow on and off | Projection table in `test_policy.py` |
| AC2 | `test_new_events_have_known_order`, `test_marked_policy_representations`, `test_existing_operator_row_is_kept` | Order function and validator matrix |
| AC3 | `test_derived_floor_is_never_a_downgrade`: Direct with Trellis or high-risk CR, actual Critical, both replay inputs | Floor table |
| AC4 | `test_collection_failure_never_changes_prepare`: metrics off, unwritable store, corrupt metrics field, raising helper, unexpected exception in the evidence check | Launch-specific preference reading, strict reading unchanged |
| AC5 | `test_retry_adds_no_policy_event`: requests prepared before and after the upgrade, resume | – |
| AC6 | `test_delivery_feedback.py`: `test_group_feedback_after_legacy_merge` (normal and reconciled merge), `test_feedback_scope_evidence`, `test_prepared_but_unbound_task_is_refused`, `test_second_incident_after_conflict`, `test_silence_stays_unknown` | Scope table, counters in `test_quality.py` |
| AC7 | `test_observation_isolation.py`: `test_every_test_class_is_classified`, `test_sentinel_store_stays_empty`, `test_guard_rejects_unisolated_copies` | Full acceptance runner |
| AC8 | `test_phantom_cleanup.py`: `test_preview_changes_nothing`, `test_signature_and_protections`, `test_named_project`, `test_unsafe_paths_are_kept`, `test_cleanup_keeps_concurrent_writers`, `test_interrupted_cleanup_is_finished` | Inventory comparison and entry name |
| AC9 | Every suite below | `test_install.py`, reading both README versions |

Affected retained behavior: explicit-tier refusals, ungrouped v1 prepares, `t3-policy.py --record`, legacy `feedback` and `import`, `prune`, contribution annotation, stored rows without provenance fields and all existing reports.

## Mandatory guard tests

These three are binding for Stage 2 by the closing decision. Each must be Red on the baseline and Green on the final commit.

- [x] I-2, guard test `test_marked_policy_representations`: default roster, several omitted slots whose order differs from the digest order, the full matrix with literal expected results, and every inconsistent marked event of the design, through import, the saved store and both replay inputs.
- [x] I-4, guard test `test_group_feedback_after_legacy_merge`: the documented `--group` command without a flow record after a normal and after a reconciled merge. Another group, task or repository is refused with zero writes.
- [x] I-6, guard test `test_cleanup_keeps_concurrent_writers`: pauses after the scan, under the lock before the rename, and after the rename, with the real publisher, annotation, clear and prune, and the reverse case for each operation.

The step-back review also named D5, D11 and D12 as recurring. Their guard tests:

- [x] I-4, guard test `test_silence_stays_unknown` (D5): deliveries with and without a gate and without feedback stay unknown and are counted, and nothing is inferred as clean.
- [x] I-6, guard test `test_interrupted_cleanup_is_finished` (D11): an interruption before the rename leaves the live task complete, also with a row added after the scan. An interruption after it is finished by one later run.
- [x] I-6, guard test `test_cleanup_keeps_concurrent_writers` (D12): a feedback event ID that is published again after an interruption before the rename gives a replay or conflict with the first body.

## Implementation checks from the design review

- [x] D6 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-quality.py import, and python3 -B plugins/t3-workflow/scripts/t3-policy.py replay with --file and with --repo","expected":"Import rejects the line, JSONL replay exits with an error, and the repository scan counts the saved row as malformed. No path counts it as a known order. The same event with actual direct is accepted.","invariant":"A marked policy event can declare an empty reviewer order only when its actual tier is direct.","scenario":"Submit an otherwise valid event with actual deep, reviewer_order_source declared, reviewers [] and omitted_reviewers [], once as derived and once with a coordinator assessment. Place the same body in the saved store for the repository replay."}
- [x] D7 [SHOULD_FIX] {"entrypoint":"The normal workflow unittest discovery command from CLAUDE.md, focused on the isolation guard.","expected":"The guard rejects the regressed fixture and detects the sentinel write. The isolated control passes under both unset and forced-on metrics.","invariant":"The normal-suite guard detects loss of early isolation on an existing classified test entry point.","scenario":"In a disposable guard fixture, retain the approved setup call and move one real recorder subprocess before it, or pass the pre-isolation environment to that subprocess."}
- [x] D7 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest discover -s plugins/t3-workflow/tests, focused on the isolation guard","expected":"The structural check rejects both copies and names the class. The sentinel run shows a write for the first copy, and the unchanged files pass with the metrics override unset and set to 1.","invariant":"The normal-suite guard fails when any test class, in any discovered Python entry point, has neither verified early isolation nor a reviewed exemption.","scenario":"In a temporary copy of a file that already has one isolated fixture class, add a plain unittest.TestCase without setUp whose test method runs a real gate command with the inherited environment. In a second copy, delete the complete setUp of an isolated class."}
- [x] D7 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest discover -s plugins/t3-workflow/tests, focused on the isolation guard","expected":"The structural guard rejects the deletion copy and names its class. The runnable unisolated control reaches the gate and creates an observation under the sentinel HOME. The isolated control leaves the sentinel store empty.","invariant":"The normal-suite guard detects complete loss of fixture isolation, and its runtime control proves that the real recorder writes under a sentinel HOME when isolation is missing.","scenario":"Delete the entire setUp in one temporary invocation-error test copy. In a companion runnable copy, initialize the test repository and workflow state independently of the isolation hook and run the real gate under metrics-enabled sentinel HOME. Run an isolated control under both supported metrics overrides."}

## Verification

While working run the single affected test file. On the final commit run from the repository root, with a private HOME for each suite:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/observability
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
bash plugins/t3-workflow/scripts/test-t3-handoff.sh
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py
```

The acceptance runner covers the other suites in `CLAUDE.md`. Independent suites can run at the same time, but with a limit that keeps the machine responsive. In the planning probe `test_peer_inquiry_unit.py` (1 failure) and `test_peer_inquiry_release.py` (9 failures) failed on unchanged source at a load average of 400 to 800. Run both alone on the baseline first, so that a load failure is not taken for a regression.

The runner's `T3_WORKFLOW_METRICS=1` pass is new evidence. The planning probe measured only the unset case.

## Stop conditions

- A step would run `cleanup-phantoms --apply` against the real `~/.t3-workflow-observations`: never do this. It is a later, separate decision of the user (PRD R4.7).
- The cleanup tests need a new persistent state or a lock wider than one task: stop and return to design.
- A test shows that a current-version writer loses an accepted record: stop, do not raise the wait limit.
- A change needs `kerrigan/`, `buildoutputs/` or visual-judge files: stop and report.

## Stage 2 evidence

Tests ran on commit `636a8eb`. Later commits change only this task folder.

- All 21 expected IDs pass (480 s, one command). The same final tests against the code before the change (`fa35974`): all 21 fail at an assertion, no error, no skip.
- Guard items: each named test is one of these 21 IDs. The matrix and inconsistent events of I-2 and the D6 case (`deep`, `declared`, empty order, derived and coordinator) are cases of `test_marked_policy_representations`. The three D7 cases are the copies of `test_guard_rejects_unisolated_copies`: late helper, captured environment, deleted setup, additional class, removed helper, with the isolated control for both metrics settings.
- D12 is `verified_replay_after_interruption` in `test_cleanup_keeps_concurrent_writers`.
- Acceptance runner, 4 suites at a time, 4,958 s: 158 of 162 runs pass, no entry point is uncovered and no suite wrote into its sentinel store. Slowest: `test-t3-cr-state.sh` 1,957 s, `test_retirement_unit.py` 1,053 s, `test_retirement_blockers.py` 717 s. The four failed runs are the two peer inquiry suites for both settings. See below.
- Peer inquiry: under a load average of 100 to 210 three cases of the unit suite and two of the release suite failed, and the reasons that the output shows are the fixed time budget. The unchanged baseline failed under load too. Alone at lower load both suites pass on this commit for both settings (4 of 4 runs, 596 s).
- `test_cleanup_keeps_concurrent_writers` passes 20 times in a row, 16 to 18 s each.
- Installer: install, `--check` and `--uninstall` pass on a temporary target. Without `policy/shadow.py`, `observability/scope.py` or `observability/cleanup.py` the installer refuses (exit 2).
- Host unit tests for a foreign owner and another filesystem: `test_cleanup_keeps_paths_of_a_foreign_owner_or_filesystem`.
- `cleanup-phantoms` never ran against the real store.
