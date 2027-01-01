# Implementation Plan: Post-Restart Orphan Running Tasks & Stalled Test-Gate Run Detection (Issue #73)

- **Trellis Task**: `01-02-watchdog-orphan-task-detection` (`.trellis/tasks/01-02-watchdog-orphan-task-detection`)
- **GitHub Issue**: [#73](https://github.com/kenxcomp/yoyo/issues/73) (`Closes #73` in PR description)
- **Design**: [design.md](design.md)
- **PRD**: [prd.md](prd.md)
- **Workflow Tier**: High-Risk TDD (Red/Blue adversarial implementation, followed by High-Risk Stage 3 CR)

## 1. Execution Sequence (Red / Blue TDD Mapping)

### Step 0 — Tracking & Prerequisite Check (Already Completed in Stage 1)
- [x] **AC1**: Bidirectional link verified between `.trellis/tasks/01-02-watchdog-orphan-task-detection` (`prd.md`, `task.json`) and GitHub Issue #73 (`https://github.com/kenxcomp/yoyo/issues/73`).

### Step 1 — Freeze TDD Contract & Disjoint Paths (Stage 2 Start)
- Freeze executable contract covering CLI flags (`--thread-observations`, `--list-thread-reads`), diagnostic codes (`orphan_running_task`, `orphan_receipt_uncertain`, `test_gate_termination_unsettled`, `test_gate_run_stale`, `test_gate_run_orphaned`, `test_gate_run_stalled`, `test_gate_run_timed_out`, `test_gate_lock_holder_stalled`, `test_gate_probe_error`, `worker_observation_error`), JSON output contracts, and `I-33`–`I-41` invariants.
- Assign disjoint paths:
  - **Red (independent business integration tests)**: new `plugins/t3-workflow/tests/test_watchdog_orphan_integration.py` (testing real `t3-flow.py group watchdog`, `group board`, `group reconcile`, and `group notify` entrypoints across temporary linked worktrees, strictly read-only filesystem/Git/signal checks, and captured sanitized real-host idle fixture).
  - **Blue (production implementation + unit tests + docs + installer)**:
    - `plugins/t3-workflow/communication/worker_observations.py` (new)
    - `plugins/t3-workflow/communication/run_diagnostics.py` (new)
    - `plugins/t3-workflow/policy/stale_run.py` (extract pure `witness_members(run)` helper retaining `cancel.members` precedence)
    - `plugins/t3-workflow/communication/groups.py` (extract pure in-memory `verify_task_identity_against_group`, wire `--thread-observations` and `--task` priority into `board`)
    - `plugins/t3-workflow/communication/drift.py` (sanitized Git env in `_read_worktree_state_readonly` & `_read_worktree_head_readonly`, non-object JSON root -> `invalid_state_root`, `include_runtime_diagnostics=True`, shared scan context / 5s probe budget, orphan + managed-run integration)
    - `plugins/t3-workflow/communication/watchdog.py` (`thread_observations`, `list_thread_reads`, command-level `observationErrors`)
    - `plugins/t3-workflow/communication/reconcile.py` (`diagnostics` + `thread_observations` on public `list_candidates`, deterministic `notification` suggestions with I-34 discriminants, keeping `candidates_of` receipt-only)
    - `plugins/t3-workflow/communication/group_cli.py` (register `--thread-observations` and `--list-thread-reads` with `getattr` defaults for manual `argparse.Namespace` callers; reject `--thread-observations` on reconcile write forms)
    - `plugins/t3-workflow/sidebar/records.py` (register all 10 diagnostic codes in `ADVISORY_DRIFT` and pass `include_runtime_diagnostics=False` in `_drift_work`)
    - `plugins/t3-workflow/scripts/install-skills.sh` & `plugins/t3-workflow/tests/test_install.py` (register `worker_observations` and `run_diagnostics`)
    - `plugins/t3-workflow/references/watchdog-template.md`, `plugins/t3-workflow/references/communication.md`, `plugins/t3-workflow/skills/t3-branch-dispatcher/SKILL.md`, `plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md`
    - Unit tests: `plugins/t3-workflow/tests/test_worker_observations_unit.py`, `plugins/t3-workflow/tests/test_run_diagnostics_unit.py`, and targeted extensions in `plugins/t3-workflow/tests/test_drift.py`, `plugins/t3-workflow/tests/test_reconcile.py`, `plugins/t3-workflow/tests/test_install.py` (ensuring `tests/test_observation_isolation.py` compliance).

### Step 2 — Implement `communication/worker_observations.py` (Blue)
- Implement safe file/stdin loading (`O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, `S_ISREG`, 8 MiB / 2,000-row bounds, `communication.contracts.decode`).
- Implement `I-39` per-answer / single-answer / oldest-capture `observedAt` freshness window (`[-5, 120]s`), marking raw un-timestamped inputs `unverified_capture_time`.
- Implement `I-35` strict 3-way `parse_env_field` BEFORE normalization (`rec["host"]` validated as absent/`None` or non-empty list before indexing, full `thread` header dict passed to `lead_evidence.environment_of(thread)`, anchored vs unanchored local route, `group_store.normalize_worktree_path`).
- Implement `I-36` whole-page `recentRuns` liveness/descending-order validation (handling opaque IDs without ordinals, cancelled-before-start `latestRunId` rollback, and rejecting newer started/active rows) and mutually exclusive `Earlier`/`Contradictory`/`Equal`/`Later`/`Unorderable` classification.
- Produce one normalized scoped observation (`idle` with `equal`/`later`, `gone`, `busy`, or `unknown` + advisory error) per bound Worker.

### Step 3 — Implement `communication/run_diagnostics.py` & `stale_run` Witness Helper (Blue)
- Extract pure `witness_members(run)` in `policy/stale_run.py` preserving `cancel.members` precedence over `watch.termination.members`.
- Implement strict shipped `activeRun` & `watch` field validation (preserving integer/boolean distinctions and legitimate zero PID/PGID).
- Implement `I-33` paired heartbeat validation (unanchored `lockWaitExpiresAt` without `lastLockWaitAt` -> `invalid_watch_heartbeat`; validated pair -> activity-independent quiet protection and unconditional `quietBase` inclusion), unconfirmed pre-execution claim handling (`watch` without `executionStartedAt`, 120s `unconfirmed_claim_overdue`), wall/quiet deadline + 30s grace + earlier-deadline/wall-tie selection, `legacy_estimate` strictly when `watch is None`, and independent `test_gate_lock_holder_stalled` surfacing.
- Implement bounded `process_identity.observe` adapter (<= 1s per probe, 5s cumulative command budget, `probe_budget_exhausted` marking, zero terminating signals) and final sanitized-path reread before returning positive findings.
- Implement `I-34` canonical notification builder with per-code `stateDiscriminant` (`terminationRecoveryClass`, `abortEligibility`, `workerState`, `latestRunRelation`, `lastHolderStalledPid`, `reused`, `basis`) and sanitized bounded `commandSummary` projection.

### Step 4 — Integrate `drift.py`, `groups.py`, `watchdog.py`, `reconcile.py`, `group_cli.py`, `sidebar/records.py` (Blue)
- Apply `I-40` sanitized Git env in `_read_worktree_state_readonly` and `_read_worktree_head_readonly` and `I-37` non-object JSON root -> `(None, "invalid_state_root")` emitting exactly one `worktree_probe_error`.
- Add pure in-memory `verify_task_identity_against_group` in `groups.py` (`I-37`), keeping `board`/`reconcile` strict group selection intact while watchdog and post-selection per-task checks fail soft.
- Implement shared `I-38` receipt verification (modern mismatch / matching partial -> `orphan_receipt_uncertain` / complete modern / legacy `continuation.resolve_legacy_predecessor` with per-receipt `ValueError` catch) and `I-41` active-slot-first `<8hex>` digest-revision unreadable result localization in both initial scan and final reread.
- Wire `--thread-observations` across `group watchdog`, `group board` (with `--task` budget priority), and read-only `group reconcile`; wire `--list-thread-reads` on `group watchdog`; use `getattr(args, ...)` defaults in `group_cli._dispatch` (D12); keep `candidates_of` receipt-only.
- Register all 10 diagnostic codes in `sidebar/records.py:ADVISORY_DRIFT` and pass `include_runtime_diagnostics=False` from `_drift_work`.

### Step 5 — Docs, Installer & Full Verification
- Register `worker_observations` and `run_diagnostics` in `plugins/t3-workflow/scripts/install-skills.sh` and `plugins/t3-workflow/tests/test_install.py`.
- Update `references/watchdog-template.md` (`--list-thread-reads` -> timestamped envelope capture -> `--thread-observations` scan -> structured report, strictly read-only), `references/communication.md`, `skills/t3-branch-dispatcher/SKILL.md`, and `skills/t3-branch-coordinator/SKILL.md`.
- Verify all Red tests fail before Blue and pass after Blue, run all guard tests and implementation checks below, run full `plugins/t3-workflow/tests`, and run isolated `install-skills.sh --target <tmp> --check` / `--uninstall`.

## 2. Acceptance Criteria & Legacy Behavior Mapping

| Acceptance Criterion | Verification Scope |
|---|---|
| **AC1**: Bidirectional Issue #73 <-> Trellis task link | Verified in Stage 1 (`prd.md`, `task.json`, GitHub Issue #73); include `Closes #73` in PR body |
| **AC2**: Post-restart orphan running-task detection | `test_worker_observations_unit.py`, `test_watchdog_orphan_integration.py`, `test_drift.py`, `test_reconcile.py` (including D8 & D13) |
| **AC3**: Orphaned & stalled `testGate.activeRun` detection reusing P1 `activeRun.watch` & `process_identity` | `test_run_diagnostics_unit.py`, `test_watchdog_orphan_integration.py` (fresh lock-wait protected, `lastHolderStalledPid` surfaced, dead/orphaned/stalled/unsettled/legacy/budget retry) |
| **AC4**: Strictly read-only (`I-14`, `I-31`), cross-repo isolation, backward compatibility | `test_watchdog_orphan_integration.py`, `test_drift.py`, `test_groups.py`, `test_sidebar.py`, `test_stale_run_review_unit.py` (D12), `test_reconcile.py`, `test_autonomous_idle.py` |
| **AC5**: Full test suite, updated docs, isolated `install-skills.sh --check` | `python3 -B -m unittest discover -s plugins/t3-workflow/tests`, `test_install.py`, `test_observation_isolation.py`, isolated `install-skills.sh --target <tmp>` + `--check` + `--uninstall` |

*Retained legacy behaviors protected by existing suites*: `test_drift.py` (existing drift codes, autonomous skip, closed-group skip, fail-soft corrupt sidecars), `test_groups.py` (strict board selector, pagination), `test_reconcile.py` (receipt consumption, convergence, `candidates_of` receipt-only), `test_sidebar.py` & `test_retirement_shared.py` (`skip_worktree`, `ADVISORY_DRIFT`), `test_stale_run_review_unit.py` (manual `argparse.Namespace`), `test_test_gate.py` & `test_run_watchdog_unit.py` (P1 untouched).

## 3. Codified Invariants & Required Guard Tests

- [ ] **I-33** (D1): `test_quiet_stall_requires_paired_heartbeat_and_survives_activity_flip` — validates paired `lastLockWaitAt`+`lockWaitExpiresAt`, activity-independent quiet protection across `activity="running"`, and rejection of unanchored far-future `lockWaitExpiresAt` as `invalid_watch_heartbeat`.
- [ ] **I-34** (D2): `test_diagnostic_notification_id_tracks_recovery_eligibility_and_replays_idempotently` — relays persisted termination across `unknown` -> `owned-live` -> `group_ended` through real `group_commands.notify`, asserting distinct IDs on action changes and exact idempotent replay.
- [ ] **I-35** (D3): `test_local_environment_matching_with_lead_link_anchor_and_args_env` — exercises malformed `rec["host"]` containers (`False`, `0`, `[]`, `{}`), non-string `args.environmentId`, literal-local + concrete anchor pairing, conflicting concrete anchors with single answer, unanchored foreign-env rejection, and `thread_not_found`.
- [ ] **I-36** (D4): `test_run_order_matrix_is_mutually_exclusive_and_rejects_contradictions` — covers `Earlier`/`Contradictory`/`Equal`/`Later`/`Unorderable`, opaque IDs with/without `recentRuns` ordinals, reversed row order with matching ordinals, cancelled-before-start `latestRunId` rollback, and newer started/active rows vetoing idle.
- [ ] **I-37** (D5): `test_sibling_corrupt_group_scope_and_non_object_state_root_single_error` — tests corrupt sibling group across `watchdog` (fail-soft) vs `board`/`reconcile` (strict selector preserved) and non-object JSON state root emitting exactly one `worktree_probe_error` with zero `test_gate_probe_error`.
- [ ] **I-38** (D8): `test_partial_or_mismatched_predecessor_result_never_suppresses_orphan` — tests mismatched modern, matching partial (`orphan_receipt_uncertain`), complete modern, genuine legacy baseline + nested `event.request`, and legacy resolver `ValueError` handled per receipt across both initial scan and final reread.
- [ ] **I-39** (D9): `test_per_answer_observed_at_prevents_batch_timestamp_refresh_and_enforces_skew_bounds` — tests per-answer `observedAt`, multi-Worker batch non-refresh, `[-5, 120]s` bounds, and raw stdin / copied-file `unverified_capture_time`.
- [ ] **I-40** (D15): `test_sanitized_git_env_blocks_git_dir_redirect_on_state_lookup` — sets conflicting inherited `GIT_DIR` / `GIT_WORK_TREE` and verifies both initial state lookup and final reread resolve the selected checkout's own state.
- [ ] **I-41** (D16): `test_unreadable_archived_result_does_not_hide_current_orphan` — uses `continuation.py:59-79` helpers to test current baseline, current `<8hex>` digest revision, archived baseline/revision outside active slot, colliding baseline name, and unreadable continuation while preserving `corrupt_sidecar`.

## 4. Reviewed Implementation Checks (Verbatim from `review-ledger.md`)

- [ ] D12 [SHOULD_FIX] {"entrypoint":"plugins/t3-workflow/communication/group_cli.py:dispatch_group (reconcile/board/watchdog branches) exercised by tests/test_stale_run_review_unit.py","expected":"dispatch_group succeeds with identical return value and side effects as before (no AttributeError) when new optional flags are absent from the Namespace, while still rejecting non-empty thread_observations on reconcile write forms.","invariant":"group_cli.dispatch_group must tolerate direct argparse.Namespace callers that omit newly added optional CLI attributes (thread_observations, list_thread_reads) without raising AttributeError.","scenario":"Invoke group_cli.dispatch_group(repo, args) with a manually constructed argparse.Namespace for group_op='reconcile' (or 'board'/'watchdog') that does not set thread_observations or list_thread_reads, matching tests/test_stale_run_review_unit.py:349-366."}
- [ ] D13 [SHOULD_FIX] {"entrypoint":"The installed group watchdog and read-only group reconcile commands consuming a saved t3_thread_read response through the documented capture workflow.","expected":"The captured idle response produces the same scoped orphan finding through both readers. The response lacking required evidence produces no Worker-dependent finding, and worktree diagnostics remain available.","invariant":"The supported Worker read path must be shown to furnish the positive idle evidence required by the diagnostic predicate.","scenario":"Capture a completed idle Worker with a bound request and no receipt on the supported in-thread host path. Exercise the captured response and a companion response with a required liveness field omitted."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"Read-only group watchdog, group board, and group reconcile through the shared receipt check in the initial scan and final reread.","expected":"The legacy resolver's refusal is handled as a stale receipt for that item. The current orphan finding is emitted when the remaining predicate holds, and the scan continues.","invariant":"A refusal from the authoritative legacy predecessor resolver cannot suppress the current orphan or escape the read-only scan.","scenario":"Use a readable legacy result with matching group, task, and Worker identities, no prior fields, and only a nested event.request naming an archived generation. Supply a fresh idle observation for the current generation. Repeat with the legacy result arriving between the two scans."}

## 5. Verification Commands

```bash
# Scoped unit & integration checks
python3 -B -m unittest \
  plugins/t3-workflow/tests/test_worker_observations_unit.py \
  plugins/t3-workflow/tests/test_run_diagnostics_unit.py \
  plugins/t3-workflow/tests/test_watchdog_orphan_integration.py \
  plugins/t3-workflow/tests/test_drift.py \
  plugins/t3-workflow/tests/test_reconcile.py \
  plugins/t3-workflow/tests/test_groups.py \
  plugins/t3-workflow/tests/test_sidebar.py \
  plugins/t3-workflow/tests/test_stale_run_review_unit.py \
  plugins/t3-workflow/tests/test_install.py \
  plugins/t3-workflow/tests/test_observation_isolation.py

# Full t3-workflow test discovery
python3 -B -m unittest discover -s plugins/t3-workflow/tests

# Isolated install integrity check
TMP_INST=$(mktemp -d) && bash plugins/t3-workflow/scripts/install-skills.sh --target "$TMP_INST" && bash plugins/t3-workflow/scripts/install-skills.sh --target "$TMP_INST" --check && bash plugins/t3-workflow/scripts/install-skills.sh --target "$TMP_INST" --uninstall && rm -rf "$TMP_INST"
```
