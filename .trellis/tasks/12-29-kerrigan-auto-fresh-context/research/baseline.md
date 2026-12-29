# Baseline of the affected suites

Measured while the contract setup was committed (`0ed18f4` to `c36e09e`). The production code equals `21fec6c`, except for the two parser options without effect. Each module ran through the test gate, six at a time on a busy computer.

| Suite | Tests | Result | Seconds |
| --- | --- | --- | --- |
| `test_cross_repo_groups.py` | 41 | OK | 372 |
| `test_cross_repo_host.py` | 7 | OK | 40 |
| `test_cross_repo_unit.py` | 44 | OK | 55 |
| `test_cross_repo.py` | 67 | OK | 151 |
| `test_install.py` | 5 | OK | 80 |
| `test_kerrigan_delivery.py` | 21 | OK | 30 |
| `test_kerrigan_replies.py` | 17 | OK | 90 |
| `test_kerrigan_requests.py` | 20 | OK | 68 |
| `test_kerrigan_unit.py` | 26 | OK | 20 |
| `test_kerrigan.py` | 31 | OK | 203 |
| `test_native_bridge_adoption.py` | 12 | OK | 226 |
| `test_native_bridge_authority.py` | 4 | OK | 28 |
| `test_native_bridge_capability.py` | 4 | OK | 11 |
| `test_native_bridge_contract.py` | 18 | OK | 1 |
| `test_native_bridge_fallback.py` | 4 | OK | 31 |
| `test_native_bridge_instructions.py` | 12 | OK | 46 |
| `test_native_bridge_lifecycle.py` | 16 | OK | 91 |
| `test_native_bridge_snapshots.py` | 15 | OK | 45 |
| `test_native_bridge_transport.py` | 12 | OK | 29 |
| `test_native_bridge_unit.py` | 83 | OK | 318 |
| `test_native_bridge_writes.py` | 15 | OK | 107 |
| `test_observation_isolation.py` | 3 | OK | 223 |

The other suites of `CLAUDE.md` were not part of this baseline.
