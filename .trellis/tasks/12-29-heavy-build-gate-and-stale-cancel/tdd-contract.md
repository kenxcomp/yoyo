# TDD contract: heavy-build deferral and stale-run cancellation

`design.md` is the authority for behavior: the invariants I-1 to I-8, its tables, and the acceptance table with the complete case lists. `implement.md` gives the mandatory guards. This file fixes names, seams, texts and test IDs. If it and the design differ in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

`BASELINE` is `288cc153e85bfb8043cdfc6f3af70f65f7cd1226`. The contract commit already has: the state validator and `references/workflow-state.schema.json` with every new key, the installer entries, and importable stubs that behave as before the feature. Blue replaces the stubs.

## 1. Interpretation of the design

- Production modules: `policy/{heavy_build,build_evidence,process_identity,stale_run,pause_fence}.py`. The pause has its own module, so that each stays within 500 lines. The names, signatures and docstrings in the stubs are the contract. Helpers beside them are free.
- `issuedRevision` is the `testGate.revision` that the issuing write produces, which is the revision it read plus one. A lease or run is covered if its value is not above `pause.revision`, or if it has none.
- `cancel.leaseRevision` names the lease that the close may drop. `null` means a lease without the key: for `newer-state` only if its HEAD is also that of the run, for `operator-abort` always. For `decision-required` the lease was revoked before.
- `cancelledRuns[].outcome`: `terminated` if the group was empty after TERM, `killed` if KILL was needed, `ended` if no signal of this feature was needed. An executor that adopts an intent and finds an empty group records `terminated`, so death directly before and directly after TERM gives the same record.
- `pause.slot` is `{"kind", "receipt"}`. For an ungrouped report `receipt` is the name of the claim file (64 hexadecimal digits). `holderStart` is an empty string if the identity cannot be read. Such a holder counts as living while its PID exists.
- `evidenceKind` is written with every new diagnosis.
- `--allow-superseded-run` prints `SUPERSEDED_RUN=<runId>` to stdout and goes on. Together with `--require-verified` it is a usage error: exit not 0 and `cannot be combined` in stderr.
- A run without `runnerStart` whose runner PID is absent and whose PGID is 0 is dead, as today.

## 2. Seams

`system` and `checkpoint` are ordinary optional parameters. Production callers of the command line pass neither. No environment variable, flag or bypass exists for tests.

- `process_identity.System` is every read of the operating system and the only sender of signals of another process. Tests subclass it. They can record `killpg`, return changed identities or snapshots, advance `monotonic` in `sleep`, or raise a `BaseException` before or after the real `killpg` to end the executor. `system=None` means `process_identity.SYSTEM`. The forwarder of the runner for `SIGINT` and `SIGTERM` keeps its direct `os.killpg`.
- `checkpoint(name)` is called synchronously in the thread of the operation. A test can change the state in it, stop or end the process, or start another command. No checkpoint is inside a lock of the state helper or of the flow. Names:

| Function | Checkpoints in order |
| --- | --- |
| `stale_run.cancel_run` | `observed`, `intent-try` (before each CAS write of the intent), `intent-written`, `terminated` (after TERM and its wait), `killed`, `close-try` (before each CAS write of the close) |
| `stale_run.close_run` | `close-try` |
| `test_gate.claim_active_run`, `unlock_final`, `grant_override` | `evaluated` (the first evaluation has passed or has found the older run as its only obstacle), then those of `cancel_run`, then `issue-try` before each CAS write |
| `test_gate.abort_active_run` | those of `cancel_run`, and `abort-try` before each CAS write of its own |
| `cmd_run` in `scripts/t3-test-gate.py` | those of the claim, `claimed`, `launcher-started`, `attach-try` (before each CAS write), `attached`, `command-started`, `command-ended`, `settle-try` (before each CAS write), `settled` |
| `pause_fence.run_report`, and `run_result` in `scripts/t3-flow.py`, for a grouped slot | `fence-read`, `slot-checked`, `pause-try` (before each CAS write), `prepared`, `published`, `actionable`, `emitted`, then those of `finish_pause` |
| the same for an ungrouped slot | `fence-read`, `published` (the flow has validated the report and released its lock), `claimed`, `pause-try`, `actionable`, `emitted`, then those of `finish_pause` |
| `pause_fence.finish_pause` | `lease-revoked`, those of `cancel_run`, `finished` |

- A checkpoint is called when its step is reached, so a report that tries to open a pause and falls back calls the names up to the step that failed, and then goes on with the report:

  | Report | Checkpoints |
  | --- | --- |
  | `slot` is `None` (another event, an archived request, `--receipt-id`) | `published`, `emitted` |
  | Grouped, slot occupied | `fence-read`, `slot-checked`, `published`, `emitted` |
  | Grouped, fence not written within its limit | `fence-read`, `slot-checked`, `pause-try` (each possibly repeated), `published`, `emitted` |
  | Ungrouped, claim file exists or cannot be created | `fence-read`, `published`, `emitted` |
  | Ungrouped, fence not written within its limit | `fence-read`, `published`, `claimed`, `pause-try` (possibly repeated), `emitted` |

  `prepared`, `claimed` and `actionable` therefore mean that the step has succeeded. If an earlier pause has to be finished, the names of `finish_pause` can come before `pause-try`, and after `emitted` they come whenever a pause is open. A test acts on the first occurrence of a name and tolerates additional ones.
- A test loads the two scripts as modules (`importlib`, `SourceFileLoader`) in a process of its own and calls `cmd_run(args, system=…, checkpoint=…)` or `run_result(args, root=…, system=…, checkpoint=…)`, with `args` from `build_parser()` or `parser()`.
- Callers look up `pause_fence.finish_pause` and `pause_fence.run_report` on the module when they call them, and `t3-flow.py` calls `continuation.publish_normal_result` and `continuation.publish_human_direct_event` through the module, so a test can patch them. This sentence was added after both roles had started. Blue got it as a message.
- Seconds are parameters (`seconds=`). The defaults are the constants in the stubs. `abort_active_run(seconds=None)` means 6. For all of them the limit is one total, with at most 0.5 seconds for the return.
- `invocation_error.run_managed_with_tee(on_started=…)`: the command starts only after `on_started(pgid)` has returned. The value `False` means "not started": nothing of the command runs and the result has `"notStarted": True`. Any other value starts it. The handlers for `SIGINT` and `SIGTERM` are installed before `on_started`.

## 3. Texts and exit codes that tests read

| Situation | Where | Text |
| --- | --- | --- |
| Heavy command at the host without a lease | hook, `check`, `run` | `TASK_FULL_FORBIDDEN_IN_STAGE` or `REPO_WIDE_FORBIDDEN_IN_STAGE`, with `heavy build`, `unlock-final`, `run --` and `grant-override` |
| The same in a child delegate | the same | `CHILD_DELEGATE_FOCUSED_ONLY`, with `heavy build` and `host` |
| Repeat of a build | the same | `ALREADY_VERIFIED_FOR_HEAD` |
| `check --json` | JSON | `tier` is the admission tier. New keys: `heavyReason` (`xcode`, `heavy-pattern`, `release-pattern` or `null`) and `evidenceKind` (`build` or `verification`) |
| Repo-wide unlock without a target after a repo-wide pass | `unlock-final` | `ALREADY_VERIFIED_FOR_HEAD`, with `--target-command` |
| Correction across kinds | `record-failure-cause` | `CORRECTION_KIND_MISMATCH` |
| Living holder of a pause at claim, unlock and override | stderr | `PAUSE_IN_PROGRESS`, with `retry` |
| A pause or older run that could not be finished | the same operations | `CANCELLATION_INCOMPLETE`, with `abort-run --kill` |
| A retained run (no proof) | the same operations | `RUN_ALREADY_IN_PROGRESS`, with `abort-run` |
| Attachment failed, nothing started | `run` | `[T3_TEST_GATE_NOT_STARTED]`, with `retry`, exit 42 |
| Run cancelled | `run` | `[T3_TEST_GATE_CANCELLED]`, exit 42, no `T3_TEST_GATE_FINAL_FAILURE` |
| Neither run nor record found | `run` | `[T3_TEST_GATE_RUN_CLEARED]`, exit 42 |
| Plain `abort-run` with an owned live run | stderr | `ACTIVE_RUN_PROCESS_ALIVE` |
| `abort-run` with or without `--kill`, unknown state | stderr | `ACTIVE_RUN_UNVERIFIED`, with the PID, the PGID and `ps` |
| `abort-run --kill`, time limit reached | stderr | `CANCELLATION_INCOMPLETE` |
| `result`, pause not opened, not finished or refused | one line of stderr | starts with `[T3_PAUSE]`. If nothing is cancelled automatically, with `abort-run --kill`. The exit status stays |

`status` has the new keys `buildRuns` and `cancelledRuns` (arrays) and `pause` (object or `null`). The evidence projection (`t3-flow.py evidence`) has `buildRuns` and `cancelledRuns`.

## 4. Points that tests rely on

- Red writes only the files of its list. Its classes inherit from `WorkflowTestGateIntegrationTests`, `ObservationFixture` or a class of the same kind, or call `isolate_home(self)` first in `setUp`. Blue classifies them in `test_observation_isolation.py` when Red is merged. No Red module copies `os.environ` at import.
- Importing `WorkflowTestGateIntegrationTests` by name into a test module makes unittest run it again. Import the module, not the class.
- Heavy commands use a stub executable `xcodebuild` in a temporary folder at the front of `PATH`. It writes its arguments to a file. No test runs a real Xcode.
- Old state files are seeded by writing the state file, as `test_test_gate.py` does, or with `update-test-gate`.
- The shared obligation fixtures are one JSON file, `tests/fixtures/build_obligations.json`: a list of `{"name", "testGate", "open": [suite keys]}`, with the text `@HEAD@` in place of the commit under test and 40 times `0` for an older one. `test_build_evidence.py` and the new block of `plugins/t3-cr-loop/scripts/test-t3-cr-state.sh` read the same file, replace the text by the HEAD of their repository and compare the open keys.
- Tests for the behavior of the baseline take the files with `git archive` of `BASELINE` from this repository. They fail if the commit is missing. They do not skip.
- Process tests use the Python interpreter, `sh`, `ps` and, if present, `timeout` or `gtimeout`. They run on macOS and Linux. Only the case with the real `timeout` may be skipped, and only where no such program exists.
- Every started process is ended in `addCleanup`. No wait is longer than 15 seconds. Prefer a checkpoint or an injected clock over sleeping. Each test class of Red finishes in about two minutes.
- Existing assertions do not change.

## 5. Test IDs

One method covers its row of the design with subtests. "New" is Red on the contract commit and Green at the end. "Kept" passes on both.

### `test_heavy_build` (AC-1, AC-2, AC-3)

New:
- `HeavyAdmission.test_archive_and_release_forms_wait_for_the_final_gate`: hook, `check` and `run`, option operands, wrapper and compound forms, texts, the stub is not executed
- `HeavyAdmission.test_release_components_and_configuration_spellings`
- `HeavyAdmission.test_lease_use_deduplication_and_override`
- `HeavyAdmission.test_child_delegate_cannot_run_a_heavy_build`
- `HeavyPolicy.test_patterns_append_from_user_and_pinned_project`
- `HeavyPolicy.test_heavy_floor_beats_focused_patterns_and_custom_runners`
- `HeavyPolicy.test_invalid_values_are_refused_like_the_other_lists`

Kept:
- `HeavyAdmission.test_trusted_exemption_is_unchanged_for_host_and_child` (D13)
- `HeavyAdmission.test_free_commands_stay_free` (AC-2)
- `HeavyPolicy.test_working_tree_cannot_change_the_pinned_policy`
- `HeavyPolicy.test_policy_without_the_new_keys_is_unchanged`

### `test_build_evidence` (AC-1)

New:
- `BuildEvidence.test_build_pass_is_no_test_evidence`: also with the real `verify-final-gate --require-verified`
- `BuildEvidence.test_failed_archive_is_satisfied_by_its_own_later_pass`
- `BuildEvidence.test_correction_needs_the_same_kind`
- `BuildEvidence.test_repo_wide_kinds_do_not_block_each_other` (D16)
- `BuildEvidence.test_status_and_projection_show_builds`
- `BuildEvidence.test_untyped_failure_refuses_build_through_every_writer` (D5)
- `SharedObligations.test_fixtures` (D5)

### `test_process_identity` (AC-7, D9, D11)

New:
- `Identity.test_own_process_identity_is_exact_and_survives_exec` (D9)
- `Identity.test_claim_records_the_identities_of_its_own_child_only` (D11)
- `Proof.test_every_failed_proof_sends_no_signal`: one subtest for each row of AC-7
- `Proof.test_leader_and_member_rules`
- `Proof.test_reused_and_legacy_records`
- `Proof.test_reused_record_is_kept_by_triggers_and_cleared_by_abort`

Kept:
- `Identity.test_direct_child_is_still_ended_by_abort_kill` (D11)

### `test_stale_run` (AC-6, AC-8, AC-9)

New:
- `Startup.test_nothing_runs_before_the_attachment`: the runner dies before it, and the retries are exhausted
- `Startup.test_run_without_identity_starts_and_is_never_signalled`
- `Cancellation.test_resisting_group_is_killed_within_the_limit`
- `Cancellation.test_timeout_wrapper_ends_with_its_descendants`
- `Cancellation.test_lock_contention_honors_deadline` (D10)
- `Cancellation.test_executor_death_before_and_after_term_gives_one_record` (D2)
- `Cancellation.test_settlement_before_the_intent_keeps_the_result`
- `Cancellation.test_intent_first_beats_every_exit_code`
- `Cancellation.test_parallel_cancellers_and_late_settlement_write_one_record`
- `Cancellation.test_unproven_group_keeps_its_record_and_names_the_exit`
- `Cancellation.test_history_keeps_the_last_twenty` (D14)
- `Abort.test_lease_issued_during_an_abort_survives` (D15)
- `Abort.test_unproven_legacy_leader_survives_plain_abort` (D12)

Kept:
- `Startup.test_spawn_errors_keep_kind_and_exit_code` (D1)
- `Startup.test_background_child_does_not_delay_the_pass` (D1)
- `Compatibility.test_old_states_load_unchanged`
- `Compatibility.test_baseline_validator_names_the_new_keys` (D7)
- `Compatibility.test_baseline_abort_signals_before_its_refusal` (D7)
- `Compatibility.test_install_check_finds_an_old_path` (D7)

### `test_stale_run_flow` (AC-4, AC-5)

New:
- `Pause.test_each_report_kind_ends_the_run_and_the_lease`: grouped normal, human-direct and ungrouped. Event, digest, wake and stdout equal those of the baseline
- `Pause.test_unused_lease_is_revoked_and_other_events_change_nothing`
- `Pause.test_admission_waits_for_a_living_report` (D3)
- `Pause.test_legacy_lease_is_revoked_after_the_counter_moved` (D8)
- `Pause.test_crash_points_of_grouped_reports`
- `Pause.test_crash_points_of_ungrouped_reports`
- `Pause.test_every_recovery_caller_finishes_once`
- `PauseRights.test_suspended_ungrouped_reports_keep_one_fence` (D4)
- `PauseRights.test_report_without_a_pause_gives_up_its_right` (D4)
- `PauseRights.test_claim_file_that_cannot_be_created` (D4)
- `PauseRights.test_replays_never_open_a_pause`
- `PauseRights.test_concurrent_reports_keep_the_living_holder`
- `NewerState.test_commit_unlock_and_run_without_manual_steps`
- `NewerState.test_replacement_lease_survives`
- `NewerState.test_stage3_unlock_cancels_only_after_every_other_check` (D6)
- `NewerState.test_strict_final_gate_and_option_rules` (D6)

Kept:
- `NewerState.test_same_state_refuses`

### `plugins/t3-cr-loop/scripts/test-t3-cr-state.sh`

New: the block `build obligations`, one check for each shared fixture, and the option rules of `--allow-superseded-run`.
The whole script takes many minutes. Called with `--only-build-obligations` it runs its setup and this block only, and without the option it runs everything.

If one intended subtest of a new method already passes on the contract, that is fine. The method must fail on the contract for its intended assertion. A method that turns out to pass completely moves to "kept", and Red reports it.

## 6. Commands

From the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_heavy_build.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_build_evidence.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_process_identity.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_stale_run.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_stale_run_flow.py'
bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh --only-build-obligations
```

The commands are independent. Run them at the same time.
