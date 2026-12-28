# Baseline of the affected suites

Measured on the contract setup, whose production code equals `d2934cbc` except for the command stubs (`wip/`, `t3-flow.py wip`, `t3-policy.py wip`, `group prepare-direct`) and their installer entries. Each module ran through the test gate. All but the first six ran six at a time.

| Suite | Tests | Result | Seconds |
| --- | --- | --- | --- |
| `test_cross_repo.py` | 67 | OK | 170 |
| `test_cross_repo_groups.py` | 41 | OK | 391 |
| `test_cross_repo_host.py` | 7 | OK | 27 |
| `test_cross_repo_unit.py` | 44 | OK | 41 |
| `test_delivery_feedback.py` | 5 | OK | 49 |
| `test_drift.py` | 2 | OK | 7 |
| `test_flow.py` | 25 | OK | 124 |
| `test_groups.py` | 16 | OK | 50 |
| `test_install.py` | 5 | OK | 61 |
| `test_kerrigan_unit.py` | 26 | OK | 26 |
| `test_observation_isolation.py` | 3 | OK | 217 |
| `test_policy.py` | 20 | OK | 0 |
| `test_project_groups.py` | 3 | OK | 3 |
| `test_reconcile.py` | 11 | OK | 96 |
| `test_retirement_blockers.py` | 46 | OK | 797 |
| `test_retirement_flow.py` | 29 | OK | 130 |
| `test_retirement_listing_unit.py` | 32 | OK | 6 |
| `test_retirement_phases.py` | 48 | OK | 598 |
| `test_retirement_plan_unit.py` | 66 | OK (skipped=1) | 163 |
| `test_retirement_recovery.py` | 47 | OK | 263 |
| `test_retirement_shared.py` | 10 | OK | 35 |
| `test_retirement_unit.py` | 102 | OK | 903 |
| `test_routing_diagrams.py` | 7 | OK | 1 |
| `test_settlement.py` | 24 | OK | 205 |
| `test_settlement_unit.py` | 57 | OK | 303 |
| `test_shadow_policy.py` | 7 | OK | 64 |
| `test_sidebar.py` | 22 | OK | 104 |
| `test_sidebar_tidy.py` | 13 | OK | 61 |
| `test_sidebar_unit.py` | 68 | OK | 32 |
| `test_standing_groups.py` | 22 | OK | 126 |
| `test_stop_guard.py` | 2 | OK | 24 |
| `test_transport.py` | 4 | OK | 16 |

`test_retirement_unit.py` finished shortly after the contract was frozen, on the same commit.

The other suites of `CLAUDE.md` were not part of this baseline.
