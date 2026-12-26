# Execution plan: standing lock creation race and expired research fixture

Requirements and locked decisions are in `prd.md`. The settled contract is in `design.md` (invariants I-1 to I-8, tests T1 to T11). Paths are relative to `plugins/t3-workflow/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes those three sections through `--scope-brief`. Anything outside them is a separate task.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/test_standing_store.py` | T1 to T11 in `LocationTest`, through `open_directory()` and the public `Directory` methods |
| Blue | `standing/location.py`, `model-settings/test_research.py` | The bounded retry and the fixture date |

The lists do not overlap and every other path stays frozen. All location tests share one file, so Blue adds no second unit-test file for the same cases. T7 is the only test that uses a private method (`_temporary`) and may use `replace()` instead.

## Steps

1. Record the baseline on macOS at the plan commit: the failing demotion test, and the failure count of `test_two_processes_never_lose_an_update` and `test_A5_two_servers_serialize_rule_writes`.
2. Red: add T1 to T11 and record the result of each ID on the baseline.
   - Expected Red: T1, T2, T3, T4, T9 (T9 on macOS only).
   - Expected preserved: T5, T6, T7, T8, T10, T11. Record these as preserved behavior, never as Red.
   - T2 asserts the literal total of 5 opens. A reference to `_CREATE_ATTEMPTS` would fail on the baseline with `AttributeError`, which proves nothing about behavior.
   - Install the `os.open` wrapper after the directory is open. Count only the target name with that `dir_fd`.
   - T9 uses the handshake before every name, bounded waits and unconditional cleanup of the children.
3. Blue: add `_CREATE_ATTEMPTS = 5` with its comment and the loop around the single `os.open` call in `Directory._open_file`. Leave the descriptor checks and all callers unchanged.
4. Blue: set `day = cache.today().isoformat()` in `model-settings/test_research.py`. The Red proof is the existing failure `ValueError: Expired evidence`.
5. Merge Red first, confirm the Red results, then merge Blue and confirm Green per ID.
6. Commit the lock fix and the fixture fix separately, so that each can be reverted alone.
7. Run the verification below on the final commit.

## Test and acceptance mapping

| Acceptance | Proof |
| --- | --- |
| AC1 | T1, T2, T3, T4 and T9 turn from Red to Green; T5 to T8, T10 and T11 stay Green |
| AC2 | 80 and 40 consecutive macOS runs, zero `FileNotFoundError` |
| AC3 | The demotion test turns Green; the expiry tests in `test_profiles.py` and `test_recommendations.py` are unchanged and pass |
| AC4 | The five suite commands pass on the final commit |
| AC5 | One evidence row per test ID with the actual baseline and final result |
| AC6 | The suites pass on Linux, or the PR states that AC6 is not verified and why |

Affected retained behavior: `read()` of a missing file, exclusive temporary files, `publish()`, `replace()`, lock rank order, lock timeouts and the seven-day expiry. The new preserved tests and the existing suites cover them.

## Implementation checks from the design review

- [ ] D1 [SHOULD_FIX] {"entrypoint":"Directory.lock() exercised by LocationTest in plugins/t3-workflow/tests/test_standing_store.py","expected":"Each subtest raises UnsafeLocation after exactly two opens, closes the returned descriptor, and reaches neither flock nor the context body.","invariant":"I-5 requires every successfully opened lock descriptor to pass owner, regular-file, and private-mode checks before flock, regardless of attempt number.","scenario":"Inject ENOENT on the first target open. On the identical second open, exercise a group-accessible regular file, a private regular file with a simulated foreign owner, and a private FIFO in separate subtests."}

Notes on D1: make T4 one test with three subtests (mode `0644`, foreign owner, FIFO with mode `0600`). Patch `getuid` only after the directory is open. A `0600` FIFO opens without blocking because the flags contain `O_NONBLOCK`.

- [ ] D2 (optional, record only): the audit text in the PR also names these paths. No code changes.
  - `standing/location.py:89` (`mkdir`), `:171` (`link`) and `:179` (`replace`) work relative to a descriptor. The review raced them with up to 24 processes and saw no ENOENT.
  - `scripts/t3-autonomous-state.sh:707` and `scripts/t3-workflow-state.sh:271` create temporary files with `O_EXCL`.

## Verification

Smallest meaningful scope while working: `LocationTest`, then the demotion test. On the final commit, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_standing_*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_autonomous_panel.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_autonomous_audit.py'
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
```

- [ ] `test_two_processes_never_lose_an_update`: 80 consecutive passes on macOS, stop at the first failure.
- [ ] `test_A5_two_servers_serialize_rule_writes`: 40 consecutive passes on macOS, stop at the first failure.
- [ ] Record platform, file system, Python version, commit and counts.
- [ ] Linux run of the five suites. The repository has no CI, and the Docker daemon was not running on this Mac during planning. Do not install or start a container runtime without approval. Without a Linux run, report AC6 as not verified.

## Stop conditions

- The retry reaches its bound while the directory exists: capture the case and report material plan drift. Do not raise the bound.
- The demotion test fails after the date fix for another reason: report it. Do not change production freshness code.
- A needed change falls outside the three files: stop and report.

## Delivery

Stage 2 ends after calibration. Stage 3 runs `/t3-cr-loop` with tier `standard` and opens a PR against `main`. No merge and no cleanup without a new authorization.
