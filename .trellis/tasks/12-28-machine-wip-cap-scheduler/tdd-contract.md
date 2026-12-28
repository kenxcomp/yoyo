# TDD contract: machine-wide coding WIP cap

Frozen with `plugins/t3-workflow/references/wip-cap.md` (commands, answers, codes, shapes). `design.md` gives the reasons, the invariants, the crash rules and the complete case lists (acceptance table). `implement.md` gives the mandatory guards. Where the design and the reference differ in form, the reference wins. Where they differ in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

`BASELINE` is `d2934cbc3d3c01ffb4cce32a377182926073d352`.

## 1. Interpretation of the design

- Queued answers and `wip_observation_required` are successful control answers with exit 0. Damage, a busy registry, a lost dispatch and invalid preferences are failures: exit code not 0, the code in stderr, nothing in stdout.
- `t3-cross-repo.py worker-launch` and `worker-send` fail in the same way, with their own exit code 2. Their check takes only the registry lock. It works while other processes hold every group and flow lock.
- All answers of existing commands keep their shape. The key `wip` is added only when there is a wake, a recovery call or a debt to report. `group board` always has `wip`.
- The recovery schedule uses `freshSession: true` (`research/host-calibration.md`). "Its own thread" in the design means this one shared thread.
- The admission ID in an origin record is `wipAdmission`: a text in the flow record, and in the group command of a marked mode. Older versions ignore it.
- A request whose only difference is epoch, batch, HOST selection or model configuration has the same ticket.
- `group complete --status completed` of a `task.resolve` or `plan.approve` counts as WIP-managed when the origin of its task names an admission, or when a ticket for that command waits. Historical and unmanaged decisions complete as before.
- An allocation pass runs in every admission, release, preference write and `wip recover`. It first withdraws expired offers.
- `read_thread` actions of `wip recover` cover leases with a recorded thread while a ticket waits. The thread of a marked lease can come from its origin record.
- A repeat of an admitted `prepare` without `--retry` behaves as before (`request in flight`).
- `environmentId` in an observation is the one that `wip_observation_required` or the `read_thread` action shows. The own environment ID of a group and `local` mean this machine.
- Reason texts of `wip observe` are informative. Tests compare `outcome`, counts and the `suspect` flag.

## 2. Points that tests rely on

- `HOME` is a temporary folder. The registry follows `HOME`. Tests read state with `wip inspect` or `group board`, never from the registry files. They may copy, truncate, corrupt, remove and restore these files as bytes, and compare a file with its own earlier bytes.
- Each registry revision is published by exactly one `os.replace` per file. The last part of its destination is `registry.mirror.json`, then `registry.json`. The path may be relative to a directory descriptor. The flow record is published by `communication.store.os.replace` and the group record by `os.replace` in `communication/group_store.py`. A test may stop or kill a child process before or after any of these calls by patching `os.replace` in a wrapper that starts the real script with `runpy`.
- The lock is `fcntl.flock` on `registry.lock`. A test may hold it to check `wip_registry_busy`, which appears within 10 seconds.
- All times of the scheduler come from `time.time()`, looked up as an attribute of the module `time` at each call. A test may patch it in the same wrapper to move the clock. `sendIntentAt` keeps its existing clock, so a test ages it in the group record, as `test_cross_repo_groups.py` does.
- `T3_FLOW_AUTO_DELIVER=0` disables delivery. A fake transport is an executable in `T3_ACP_MCP_CALL`, as in `test_transport.py`.
- Capabilities, HOST batches, Workers and worker states are made with the real scripts, as in `tests/observation_support.py` and `tests/cross_repo_support.py`.
- Every new test class of Red inherits, directly or not, from `ObservationFixture` or `SidebarFixture`, so the isolation guard classifies it without a new table entry. No module of Red keeps a copy of `os.environ` at import time.
- The stubs `wip ...`, `t3-policy.py wip` and `group prepare-direct` print `{"outcome": "not_implemented"}` with exit 0. Blue replaces them.
- `ObservationFixture.setUp`, `SidebarFixture.setUp` and `CrossRepoFixture.setUp` never set a cap, so new tests run with the default of 3. Blue puts the cap of `0` for the existing suites into the test module that needs it, or into `ObservationFixture.preferences`. The base class of Red's tests sets its own preferences and does not call that method.
- The file lists of both roles are in `tdd-paths.json`. Every other file is frozen.
- A test never needs a flag or a variable that production code reads only for tests.

## 3. Test IDs

New behavior, Red on the contract commit. IDs are `<module>.<class>.<method>`. One method covers its row of the design with subtests.

`test_wip_admission.Admission`
- `test_three_slots_over_repositories_and_groups` (AC-1, CE-1; the queued answer, unchanged flow bytes, command, claim, permit)
- `test_race_for_the_last_slot` (AC-1, I-2, independent processes)
- `test_fifo_wakes_and_claims` (AC-2, exact wakes, no bypass by a newcomer)
- `test_v1_task_behind_grouped_leases` (AC-2, I-9)
- `test_project_ceiling_and_execution_project` (AC-7, a declared cross-repository run counts for its target)

`test_wip_admission.Routes`
- `test_exempt_planning_at_full_capacity` (AC-3)
- `test_counted_routes_at_full_capacity` (AC-3, every tier and marked mode through its command)
- `test_single_track_approval_is_counted` (AC-3)

`test_wip_admission.Preferences`
- `test_scopes_revisions_and_limits` (AC-7)
- `test_raised_or_removed_ceiling_wakes_waiters` (AC-7)
- `test_invalid_cap_refuses_and_invalid_metrics_does_not` (D9)

`test_wip_flow.Pausing`
- `test_pause_wakes_next_and_resume_waits` (AC-4, CE-3)
- `test_changed_host_and_rotation_keep_the_place` (D7, I-3)
- `test_decision_completes_only_after_dispatch` (AC-4)
- `test_v1_waiter_resumes_after_wake_and_repair` (D6, I-9)

`test_wip_flow.Terminal`
- `test_no_lease_survives_a_terminal_event` (D5, I-8; every tier, stage and event)
- `test_reconcile_and_duplicates_release_once` (AC-6)
- `test_retry_and_bind_reuse_the_lease` (AC-9)

`test_wip_flow.History`
- `test_historical_records_are_gated_at_their_next_transition` (AC-9)

`test_wip_marked_modes.Direct`
- `test_direct_launch_pause_resume_and_release` (AC-6)
- `test_repeat_window_and_rotation` (AC-5)
- `test_rejected_steer_keeps_live_launch_lease` (D3, I-4)

`test_wip_marked_modes.CrossRepository`
- `test_launch_pause_resume_and_release` (AC-6)
- `test_resolution_waits_for_release_and_fifo` (D3, I-7)
- `test_steer_joins_only_a_live_run` (AC-6, occupancy 1, a racing observation)
- `test_send_crashed_before_intent_is_executable_after_rotation` (D4, I-1)

`test_wip_marked_modes.Observing`
- `test_deleted_thread_releases_only_its_own_lease` (D11, I-4)
- `test_unproven_observations_release_nothing` (AC-6)
- `test_closure_and_settlement` (AC-6; settlement, retirement, close, forced close with a live run)

`test_wip_recovery.Crashes`
- `test_crash_at_each_boundary` (AC-5)
- `test_drain_keeps_unconfirmed_reservation` (D1, I-10)

`test_wip_recovery.Offers`
- `test_unclaimed_offer_expires_and_defers` (AC-5)
- `test_lost_and_disabled_delivery_is_replayed` (AC-5)
- `test_attention_for_dead_dispatchers` (AC-5, I-9; waiting side and releasing side)
- `test_rotation_with_unmatched_send_intent` (D2, I-9)

`test_wip_recovery.Registration`
- `test_registration_survives_crash_and_drain_race` (D1, I-10)
- `test_arming_calls_ticks_and_retirement` (AC-5; the exact call, one ID for two callers, lost reply, duplicate, foreign ID)
- `test_stale_and_unavailable_registration` (AC-5)

`test_wip_repair.Loss`
- `test_lost_store_requires_override_and_recounts_before_payload` (D8, I-11)
- `test_no_payload_while_damaged` (D8, I-11; also at ceiling 0, results are still saved)

`test_wip_repair.Mirror`
- `test_mirror_restores_leases_and_order` (D8, I-11)
- `test_repair_counts_inflight_reservation` (D8, I-11)
- `test_interrupted_initialization_is_not_damage` (D8, I-11)

`test_wip_repair.Safety`
- `test_unsafe_store_and_busy_lock` (AC-7)

`test_wip_visibility.Projection`
- `test_board_and_inspect_show_the_same_state` (AC-8; positions before paging, scheduling of a task, redaction)
- `test_readers_create_nothing` (AC-8, I-6; fresh store, board, watchdog, inspect)

`test_wip_visibility.Documents`
- `test_documents_name_the_limits_and_steps` (D12; English and Chinese README, policy, communication, cross-repo, legacy coordinator, both ADRs, Dispatcher and coordinator skills)

Preserved behavior. These may pass before and after, and are never counted as Red:

- `test_wip_admission.Preserved.test_undeclared_and_linked_launches_are_not_counted` (D12)
- `test_wip_visibility.Preserved.test_strict_scans_stay_clean` (D10, AC-8)
- `test_wip_visibility.Preserved.test_unset_cap_keeps_the_preferences_answer` (AC-7)
- All existing suites. No existing assertion changes. Fixtures that start more than three unconsumed launches under one `HOME` get a global cap of `0` in their own preferences or a fresh `HOME`.

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_wip_*.py'
```
