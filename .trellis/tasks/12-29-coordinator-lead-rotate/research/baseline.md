# Baseline of the affected suites

Measured on the contract setup `2292568b`, whose production code equals `21fec6c6` except for the command stubs. Each module ran through the test gate, four at a time on a busy computer (load 80 to 230 on 16 cores).

| Suite | Tests | Result | Seconds |
| --- | --- | --- | --- |
| `test-t3-autonomous-state.sh` | 176 | OK | 92 |
| `test_autonomous_archive.py` | 5 | OK | 13 |
| `test_autonomous_audit.py` | 22 | OK | 24 |
| `test_cross_repo.py` | 67 | OK | 313 |
| `test_cross_repo_groups.py` | 41 | OK | 450 |
| `test_flow.py` | 25 | OK | 153 |
| `test_install.py` | 5 | OK | 69 |
| `test_kerrigan.py` | 31 | OK | 460 |
| `test_kerrigan_replies.py` | 17 | OK | 192 |
| `test_observation_isolation.py` | 3 | OK | 189 |
| `test_patrol_idle.py` | 10 | OK | 122 |
| `test_patrol_lifecycle.py` | 10 | OK | 70 |
| `test_patrol_recovery.py` | 10 | OK | 74 |
| `test_patrol_resume.py` | 11 | OK | 117 |
| `test_patrol_unit.py` | 39 | OK | 164 |
| `test_peer_inquiry.py` | 37 | 1 failure, see below | 428 |
| `test_peer_inquiry_unit.py` | 80 | OK (skipped=1) | 633 |
| `test_project_groups.py` | 3 | OK | 3 |
| `test_retirement_flow.py` | 29 | OK | 160 |
| `test_retirement_phases.py` | 48 | OK | 579 |
| `test_retirement_unit.py` | 102 | OK | 932 |
| `test_sidebar.py` | 22 | OK | 187 |
| `test_sidebar_unit.py` | 68 | OK | 56 |
| `test_transport.py` | 4 | OK | 14 |

`test_peer_inquiry.Auditing.test_shared_default_session_keeps_both_outcomes` failed once with `declined` instead of `released`. Its evidence has a time limit, and the module ran beside three others. The test passed three times out of three when it ran alone on the same commit.

The other suites of `CLAUDE.md` were not part of this baseline.
