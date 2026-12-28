# Execution plan: Machine-wide coding WIP cap scheduler

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-11 and the acceptance table). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes these three sections through `--scope-brief`. Anything outside them is a separate task: no panel or UI control, no synchronization between machines, no gate for heavy builds. Workers that already run are never stopped, refused or messaged.

`feat/yoyo-native-ui-bridge` and `feat/cr-test-only-p3-and-tiered-testing` are in progress. Do not change `plugins/t3-cr-loop/`, `plugins/t3-tri-plan/`, `model-settings/` or a file that only one of those branches adds. In files that both sides need, such as `policy/preferences.py` and the installer, make small additions and no reformatting. Rebase before the PR and run the affected suites again.

The design review was closed by a user decision after five rounds (`dispose_and_close_review`). These limits are accepted and are not reopened:

- (a) Undeclared `remote-legacy` and raw `non-shared-legacy` launches, raw host calls, older plugin versions and human-direct continuations are not enforced and not counted.
- (b) If both registry files are lost and the operator overrides the repair, a live run is not counted until its next managed step, and old tickets are not woken. Deleting the whole directory looks like first use.
- (c) The recovery schedule uses some model tokens while work waits. No script can call the host, so one agent has to make the first schedule call.

## Stop conditions

Stop and report `blocked-replan-required` through the result channel if:

- the host calibration in step 1 shows that an unbound schedule does not open its own thread, or cannot be found by title or deleted;
- a mandatory guard below cannot be made green as the design describes. Do not weaken the test;
- a change to a frozen schema (`command`, `event`, `group-command`, `group-notification`) or to the lock order becomes necessary.

If a deleted thread can still have an active run, do not stop. `thread_not_found` then releases nothing, and the documentation names the permanent suspect, as the design says.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/wip_support.py`, `tests/test_wip_admission.py`, `tests/test_wip_flow.py`, `tests/test_wip_marked_modes.py`, `tests/test_wip_recovery.py`, `tests/test_wip_repair.py`, `tests/test_wip_visibility.py` | Business tests through the real scripts, real Git repositories and independent processes under a temporary `HOME` |
| Blue | New package `wip/`, `policy/preferences.py`, `scripts/t3-policy.py`, `scripts/t3-flow.py`, `communication/{group_store,store,groups,group_commands,group_receipts,group_cli,reconcile,settlement,delivery}.py`, `crossrepo/{guard,routes}.py`, `retirement/execute.py`, `scripts/install-skills.sh`, `tests/test_wip_unit.py`, `tests/test_install.py`, fixtures named in step 8, isolation classes in `tests/test_observation_isolation.py`, skills, references, READMEs, ADRs | Implementation, unit tests, documentation |

The lists do not overlap. `wip/` has one module each for storage, allocator, flow adapter, marked-mode adapter, evidence, recovery, delivery and CLI, with at most 500 lines per module. Existing large files get narrow hooks only. Other existing tests stay frozen. No production flag or bypass is added for tests.

## Steps

Do not release between steps 4 and 7. In that range admission exists without all of its release and recovery paths. Enforcement is switched on in step 7.

1. **Calibrate the host.** With sample data, create one unbound interval schedule. Check that a run opens its own thread in the project of the creator, finds its schedule by title and deletes it. Check the fallback acknowledgment of a wake. Read a deleted thread and check whether it can still have an active run. Record the results without private IDs or paths. Remove every schedule and thread that the calibration created.
2. **Freeze the contract.** Fix commands, options, output keys, outcome codes (`queued_for_wip_slot`, `wip_observation_required`, `wake_recovery_unavailable`), record shapes and test IDs in the TDD contract. Record the baseline of the affected suites. Red writes the tests. Behavior that is kept is recorded as preserved, never as Red.
3. **Storage and preferences.** Registry, mirror, lock with the `initialized` mark, repair, the rank-6 lock class, `t3-policy.py wip`, and the read-only projection.
4. **Allocator and flow.** Tickets, offers, leases, the lease check before every payload, `prepare`, `--retry`, `bind`, consume, reconcile and resume-convergence for `local-v2` and v1.
5. **Marked modes.** `group prepare-direct`, the lease check in `worker-launch` and `worker-send`, steer and resolution rules, the shared verifier and `wip observe`.
6. **Recovery.** Sweep, unconfirmed reservations, wakes, attention message, arming, tick and drain, `wip recover`, rejection, settlement, retirement, close and slot reuse.
7. **Switch on.** Enable enforcement and recovery together. Merge Red first, confirm Red for each ID, merge Blue, confirm Green for each ID.
8. **Existing fixtures.** Run every suite of `CLAUDE.md` once. Fixtures that start more than three unconsumed launches under one `HOME` set a global cap of `0` in their own preferences or use a fresh `HOME`. Known cases are `test_shadow_policy.py` and `test_cross_repo_groups.py`. No assertion changes.
9. **Documentation.** Dispatcher skill (queued answers, arming, wakes, observations, schedule tools in the fallback list), coordinator skill (attention message, rotation with an unmatched send), `references/{communication,cross-repo,legacy-coordinator,policy}.md`, `README.md` and `README_CN.md` of the plugin, and both ADRs. Name the limits (a) to (c). Update the installer list.
10. **Verify** on the final commit, as listed below.

Steps 4 and 5 share the storage API of step 3 and can overlap once it is frozen. Step 6 needs both.

## Test and acceptance mapping

The complete case list of each row is in the acceptance table of `design.md`. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC-1, AC-2 / CE-1 | `test_wip_admission.py`: several repositories and groups, a race for the last slot, exact wakes in FIFO order | Allocator table over ceilings, sequences and deferrals |
| AC-3 / CE-2 | `test_wip_admission.py`: every route and tier through its real command at full capacity | Classification table |
| AC-4 / CE-3 | `test_wip_flow.py`: pause, wake, resume, changed HOST preference, rotation while queued | Ticket key table |
| AC-5 | `test_wip_recovery.py`: a crash at each boundary, dead Dispatchers, all registration cases | Derivation of `arming`, `armed` and `stale` |
| AC-6 / CE-4 | `test_wip_flow.py` for terminal events, `test_wip_marked_modes.py` for launch, pause, resume, steer, refusal, deletion and closure | Release predicate as a table |
| AC-7 / CE-4 | `test_wip_repair.py` for damage and loss, `test_wip_admission.py` for preferences | Unsafe paths, modes, ownership and lock order |
| AC-8 / CE-4 | `test_wip_visibility.py`: board, watchdog and inspect with equal directory inventories, scans of sidebar and cross-repository | Redaction of the projection |
| AC-9 | `test_wip_flow.py`: historical v1, v2 and legacy records | Record readers without lease fields |
| AC-10 / CE-5 | All suites of `CLAUDE.md` | Isolation classes, temporary install with `--check` |
| AC-11 / CE-6 | Red-to-Green record for each ID | Calibration, Stage 3 review and PR evidence |

Affected behavior that is kept: `prepare`, `bind`, `consume`, `--retry`, `group claim`, `group complete`, `group task-state`, `group remote-state`, the send window of cross-repository commands, `bootstrap`, `group close`, settlement, retirement, `bind-dispatcher --rotate`, board, watchdog, preferences of all layers and the result schemas.

## Implementation checks from the design review

The ledger generated no rows for this section.

## Mandatory guards from the design review

**These guards are conditions for Stage 2, not suggestions.** The last correction of D8 had no independent review. Its guard is its first independent check, so the Red author writes it from `design.md` before the implementation is visible.

- [ ] D8, I-11: `tests/test_wip_repair.py::test_lost_store_requires_override_and_recounts_before_payload`
  - Both files are removed and the lock file is kept. `prepare` refuses. `wip repair` refuses until `--accept-lost-registry`, which is recorded and shown on the board.
  - A cross-repository launch and a send intent are committed, and the override runs before their first render. `worker-launch` and `worker-send` return a call only after the request is counted in the new generation.
  - While the registry is damaged, `prepare`, `--retry`, `group prepare-direct`, `worker-launch` and `worker-send` return no payload.
  - Sender, age and no-replay rules still refuse what they refuse today.
- [ ] D8, I-11: `tests/test_wip_repair.py::test_mirror_restores_leases_and_order`, with a write interrupted before and after each file, a forced close and a reused group slot. Leases, observed ends, project attribution and FIFO order are restored. A crash at each step of the initialization is not damage.
- [ ] D8, I-11: `tests/test_wip_repair.py::test_repair_counts_inflight_reservation`
- [ ] D1, I-10: `tests/test_wip_recovery.py::test_drain_keeps_unconfirmed_reservation`
- [ ] D1, I-10: `tests/test_wip_recovery.py::test_registration_survives_crash_and_drain_race`
- [ ] D2, I-9: `tests/test_wip_recovery.py::test_rotation_with_unmatched_send_intent`
- [ ] D3, I-7: `tests/test_wip_marked_modes.py::test_resolution_waits_for_release_and_fifo`
- [ ] D3, I-4: `tests/test_wip_marked_modes.py::test_rejected_steer_keeps_live_launch_lease`
- [ ] D4, I-1: `tests/test_wip_marked_modes.py::test_send_crashed_before_intent_is_executable_after_rotation`
- [ ] D6, I-9: `tests/test_wip_flow.py::test_v1_waiter_resumes_after_wake_and_repair`

Classes without a named guard in the ledger are covered as follows:

- [ ] D5, I-8: `tests/test_wip_flow.py`: a table over all tiers, stages and terminal events leaves no lease, including Stage 1 of an ordinary single-track task.
- [ ] D7, I-3: `tests/test_wip_flow.py`: a changed HOST preference and a rotation keep ticket and position, and the payload uses the fresh selection.
- [ ] D9: `tests/test_wip_admission.py`: an invalid `metrics` field does not refuse admission. Step 8 covers the existing fixtures.
- [ ] D10, I-6: `tests/test_wip_visibility.py`: no file appears in `t3-flow-v1/` or `t3-project-groups-v1/` while tickets exist.
- [ ] D11, I-4: `tests/test_wip_marked_modes.py`: a deleted thread releases its own lease and no other, and another read error releases nothing.
- [ ] D12: `tests/test_wip_admission.py`: an undeclared `remote-legacy` launch is neither refused nor counted, and the documentation test finds the named limit.

Further invariants: I-2 (AC-1, AC-2) and I-5 (AC-7).

## Verification

From the repository root, while working: the `test_wip_*.py` files, `test_policy.py`, `test_flow.py`, `test_project_groups.py`, `test_groups.py`, `test_standing_groups.py`, `test_shadow_policy.py`, `test_reconcile.py`, the `test_cross_repo*.py`, `test_retirement_*.py` and `test_sidebar*.py` files, `test_transport.py` and `test_install.py`. On the final commit: every command in the Verification section of `CLAUDE.md`, the isolation acceptance runner for the new test files by name, and `install-skills.sh` with a temporary `--target`, then `--check` and `--uninstall`.

No `REVIEW.md` exists, and no rule entry was requested.

## Rollback

Set the ceilings to `0` and run `wip recover` until the queue is empty and the recovery schedule has deleted itself. Then revert the source. Older versions ignore the admission ID. Keep `~/.config/t3-workflow/wip/` for a later installation.
