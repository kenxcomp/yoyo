# Baseline of the affected suites

Measured on the contract setup, whose production code equals `c491bba5` except for the command stubs and their installer entries. Each module ran through the test gate, most of them six at a time on a busy computer.

| Suite | Tests | Result | Seconds |
| --- | --- | --- | --- |
| `test-t3-autonomous-state.sh` | 13 | OK | 83 |
| `test_autonomous_archive.py` | 5 | OK | 13 |
| `test_autonomous_audit.py` | 22 | OK | 29 |
| `test_autonomous_panel.py` | 14 | OK | 45 |
| `test_autonomous_panel_web.mjs` | - | OK | 1 |
| `test_cross_repo.py` | 67 | OK | 193 |
| `test_cross_repo_groups.py` | 41 | OK | 558 |
| `test_cross_repo_host.py` | 7 | OK | 47 |
| `test_cross_repo_unit.py` | 44 | OK | 66 |
| `test_flow.py` | 25 | OK | 204 |
| `test_groups.py` | 16 | OK | 92 |
| `test_install.py` | 5 | OK | 63 |
| `test_native_bridge_adoption.py` | 12 | OK | 377 |
| `test_native_bridge_authority.py` | 4 | OK | 41 |
| `test_native_bridge_capability.py` | 4 | OK | 14 |
| `test_native_bridge_contract.py` | 18 | OK | 3 |
| `test_native_bridge_fallback.py` | 4 | OK | 54 |
| `test_native_bridge_instructions.py` | 12 | OK | 63 |
| `test_native_bridge_lifecycle.py` | 16 | OK | 106 |
| `test_native_bridge_snapshots.py` | 15 | OK | 58 |
| `test_native_bridge_transport.py` | 12 | OK | 32 |
| `test_native_bridge_unit.py` | 83 | OK | 442 |
| `test_native_bridge_writes.py` | 15 | OK | 181 |
| `test_observation_isolation.py` | 3 | OK | 359 |
| `test_project_groups.py` | 3 | OK | 5 |
| `test_reconcile.py` | 11 | OK | 165 |
| `test_retirement_blockers.py` | 46 | OK | 903 |
| `test_retirement_flow.py` | 29 | OK | 214 |
| `test_retirement_listing_unit.py` | 32 | OK | 19 |
| `test_retirement_phases.py` | 48 | OK | 712 |
| `test_retirement_plan_unit.py` | 66 | OK (skipped=1) | 260 |
| `test_retirement_recovery.py` | 47 | OK | 340 |
| `test_retirement_shared.py` | 10 | OK | 41 |
| `test_retirement_unit.py` | 102 | OK | 936 |
| `test_standing_groups.py` | 22 | OK | 260 |
| `test_transport.py` | 4 | OK | 14 |

The other suites of `CLAUDE.md` were not part of this baseline.
