# Baseline of the affected suites

"Before" is the plan commit, whose code equals `288cc153`. "Contract" is the contract commit: the state validator and its schema with the new keys, the stub modules, and optional parameters that nothing reads yet. The suites ran seven at a time, while other work kept the load of the machine between 100 and 350.

| Suite | Before | Contract |
| --- | --- | --- |
| `test-t3-workflow-state.sh` | OK, 38 s | not run |
| `test_build_correction` | 10 tests, OK, 131 s | not run |
| `test_build_documents` | 1 tests, OK, 2 s | not run |
| `test_build_outputs_unit` | 120 tests, OK, 432 s | not run |
| `test_build_registration` | 24 tests, OK, 94 s | not run |
| `test_build_settlement` | 13 tests, OK, 99 s | not run |
| `test_delivery_feedback` | 5 tests, OK, 140 s | not run |
| `test_drift` | 2 tests, OK, 13 s | not run |
| `test_flow` | 25 tests, OK, 212 s | 25 tests, OK, 268 s |
| `test_groups` | 16 tests, OK, 102 s | 16 tests, OK, 135 s |
| `test_install` | 5 tests, OK, 107 s | 5 tests, OK, 141 s |
| `test_invocation_error` | 7 tests, OK, 68 s | 7 tests, OK, 115 s |
| `test_observation_isolation` | 3 tests, OK, 265 s | 3 tests, OK, 341 s |
| `test_peer_inquiry` | 37 tests, OK, 350 s | not run |
| `test_peer_inquiry_release` | 14 tests, FAILED (failures=4), 573 s | not run |
| `test_peer_inquiry_unit` | 80 tests, OK, 669 s | 80 tests, FAILED (failures=4, skipped=1), 631 s |
| `test_policy` | 20 tests, OK, 1 s | not run |
| `test_project_groups` | 3 tests, OK, 4 s | not run |
| `test_reconcile` | 11 tests, OK, 125 s | not run |
| `test_stop_guard` | 2 tests, OK, 33 s | not run |
| `test_test_gate` | 15 tests, OK, 201 s | 15 tests, OK, 253 s |
| `test_transport` | 4 tests, OK, 17 s | not run |

The failures of the two `test_peer_inquiry` files under the highest load are answers `time_budget` and barriers that were not reached in time. The unit file passes on the code before the contract. The contract does not change `inquiry/`. Both are repeated on a quieter machine, and the results are in `red-to-green.md`, together with `test-t3-cr-state.sh`, which was still running when the contract was frozen.
