# Baseline of the existing suites

Measured on the contract commit `04db96d`, whose production code equals `f5739c8e` except for the stub `scripts/t3-visual-gate.py`. All runs went through the test gate, one module at a time.

| Suite | Result |
| --- | --- |
| `test_flow.py` | 25 tests, OK |
| `test_groups.py` | 16 tests, OK |
| `test_reconcile.py` | 10 tests, OK |
| `test_test_gate.py` | 15 tests, OK |
| `test_settlement.py` | 24 tests, OK |
| `test_standard.py` | 11 tests, OK |
| `test_peer_inquiry.py` | 37 tests, FAILED (failures=1) |
| `test_policy.py` | 12 tests, OK |
| `test_install.py` | 5 tests, OK |
| `test_routing_diagrams.py` | 3 tests, OK |
| `test_autonomous_archive.py` | 5 tests, OK |
| `test_autonomous_audit.py` | 22 tests, OK |
| `test_autonomous_panel.py` | 14 tests, OK |
| `test_standing_authority.py` | 38 tests, OK |
| `test_standing_concurrency.py` | 23 tests, OK |
| `test_standing_group_rules.py` | 34 tests, OK |
| `test_standing_groups.py` | 22 tests, OK |
| `test_standing_store.py` | 29 tests, OK |
| `test_standing_workflow_subject.py` | 3 tests, OK |
| `test-t3-workflow-state.sh` | 121 passed, 0 failed |
| `test-t3-autonomous-state.sh` | 151 passed, 0 failed |
| `test-t3-cr-state.sh` | 143 passed, 0 failed |
| `replay.py verify-baseline` | verified |

## Known unstable test

`test_peer_inquiry.Auditing.test_shared_default_session_keeps_both_outcomes` failed in the suite run and in three single runs (`declined` instead of `released`). It also failed twice on an untouched export of `f5739c8e`, once with a clean environment, and passed twice there minutes later without a relevant change. The load average was about 195. The failure exists before this task and depends on timing. The cause was not investigated further. A later failure of this test needs a comparison with `f5739c8e` under the same load.

The hook baseline is measured by `test_visual_gate_push.Preserved.test_ungated_hook_equals_the_baseline` itself. The suites of `CLAUDE.md` that are not listed here were not part of this baseline.

## Load-sensitive failures seen in the final run

`test_peer_inquiry_release.Racing.test_lockfile_staged_before_the_action` and `test_two_answers_at_once` failed on `1b1d993` with `declined` instead of `released`, at a load average of 110 to 240 on 16 cores (an unrelated Xcode build). The logged reason is `time_budget`: `inquiry/release.py` allows 3 seconds.

- Three repeats of both tests, run at the same time on `1b1d993` and on an export of `f5739c8e`, failed 6 of 6 times on each side.
- Both pass on an export of `1b1d993` with `SECONDS = 60` and a longer wait in the test helper.
- This task changes no file below `inquiry/` and neither test.
- At a load average of 20 to 50, both unmodified tests passed 3 of 3 times on `1b1d993`. A full rerun of the module still failed once in `test_two_answers_at_once` (both answers declined), as the base does.
