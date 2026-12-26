# Fix standing lock creation race on macOS and expired research test date

Two pre-existing defects on `main` in `plugins/t3-workflow/`, found while verifying PR #46.

## Goal & User Scenario

Keep the t3-workflow test suite and multi-process standing-rule locking reliable on macOS and immune to calendar drift.

A user who saves standing rules from two panels at the same moment can lose one request to an internal `FileNotFoundError`. A contributor who runs the documented suites a week after the fixtures were written gets a failure that has nothing to do with their change.

## Locked Decisions

1. Defect 1 — Fix macOS concurrent lock-file creation race in plugins/t3-workflow/standing/location.py (_open_file / lock):
   - On macOS (APFS / Darwin VFS), concurrent processes calling os.open(..., O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK, 0o600, dir_fd=self.fd) on a not-yet-existing lock file (such as rules.lock) transiently raise FileNotFoundError (ENOENT) in the losing process, reproducing in test_two_processes_never_lose_an_update (39/80 failures on main) and test_A5_two_servers_serialize_rule_writes (5/40 failures on main).
   - Fix _open_file (or lock-file open path) to handle this macOS concurrent creation race cleanly with bounded retry while strictly preserving EVERY existing security invariant (SR-I-17, SR-I-4): O_NOFOLLOW symlink refusal (UnsafeLocation on ELOOP), owner UID verification, regular-file & private-mode (0o077) check, dir_fd confinement, and lock rank ordering. Do not weaken read() (where missing file must still return None) or non-O_CREAT opens.
   - Audit any sibling callers of Directory._open_file / lock in standing/ (and autonomous_audit/ if applicable) so no other lock or create path remains vulnerable to the same macOS race.
2. Defect 2 — Fix expired sample evidence date fixture in plugins/t3-workflow/model-settings/test_research.py:
   - test_activating_newer_evidence_marks_stale_profile_demoted_without_dropping_guards currently fails on main with ValueError: Expired evidence because its fixture uses a hardcoded calendar date that aged past the freshness window.
   - Replace hardcoded calendar-sensitive fresh-evidence dates in test_research.py (and audit sibling tests in plugins/t3-workflow/model-settings/ and plugins/t3-workflow/recommendations/ for any other hardcoded fresh dates that will rot over time) with dynamic recent UTC dates (relative to today), while preserving deterministic explicit-expiry tests.

## Non-Goals

- Do not weaken any symlink, ownership, permissions, checkout-refusal, or lock-order security invariants in standing/location.py.
- Do not change production evidence-expiry policy or freshness thresholds in recommendations/ or model-settings/.
- Keep the PR tightly scoped to these two pre-existing defects and their regression/stress tests.

## Remaining Assumptions

- CR tier for this task is standard (CR_LOOP_TIER=standard).
- Base branch is origin/main at 3adf36b762cfa14b80e222dfc0d39c6c446b8bea; publish authorized to open PR targeting main (no auto-merge, no auto-cleanup).

## Measured facts (baseline 3adf36b)

A probe raced 2 and 4 processes on 3000 fresh file names per flag set (Darwin 27.4.0, Python 3.14.5, APFS temporary directory).

| Open form | Flags | ENOENT in the losers |
| --- | --- | --- |
| relative to `dir_fd` | `O_RDWR\|O_CREAT`, with and without `O_NOFOLLOW`, `O_NONBLOCK`, `O_CLOEXEC` | about 2900 of 3000 names |
| relative to `dir_fd` | `O_CREAT\|O_EXCL` | none, always the correct `FileExistsError` |
| absolute path | all of the above | none |

- The trigger is `dir_fd` plus `O_CREAT` without `O_EXCL`. `O_NOFOLLOW` is not needed to trigger it.
- Every affected open succeeded on the immediate second attempt, with 2 and with 4 processes. This is an observation, not a kernel guarantee.
- ENOENT is also the honest answer when the open directory itself was removed. That case never recovers and must still surface.
- `Directory._open_file` has three callers: `read()` (`O_RDONLY`), `_temporary()` (`O_WRONLY|O_CREAT|O_EXCL` on a random name) and `lock()` (`O_RDWR|O_CREAT`). Only `lock()` has the affected form.
- `Directory.lock` is used by `standing/store.py`, `standing/context.py`, `autonomous_audit/confirmations.py`. All of them gain from one fix in `standing/location.py`.
- All other `O_CREAT` lock opens in the plugin (`standing/context.py` `active_groups_lock`, `communication/`, `model-settings/settings.py`, `policy/`, `recommendations/cache.py`, `retirement/`, `retry/`) use an absolute path without `dir_fd` and did not show the race.
- `recommendations/cache.py` has `TTL_DAYS = 7` and compares with the UTC date from `recommendations/evidence.py` `today()`. The fixture in `test_research.py` uses `day = "2026-12-18"`.
- The only other literal date in the two test directories is `selectedAt="2026-12-15T00:00:00+00:00"` in `test_personal_feedback.py`, inside a hand-written legacy receipt that must be rejected for its duplicate targets.
- The explicit-expiry tests move the clock with a patched `today()` (`test_profiles.py`, `test_recommendations.py`). They do not depend on the calendar.

## Requirements

- R1. Opening a lock file that several processes create at the same time succeeds in every process.
- R2. The retry is bounded and applies only to a non-exclusive creating open that reports ENOENT. When the bound is exhausted the caller sees `FileNotFoundError`.
- R3. Every attempt keeps the same flags, mode and `dir_fd`. The descriptor that is finally returned passes the owner, regular-file and private-mode checks. ELOOP is `UnsafeLocation` on the first attempt and is never retried.
- R4. `read()` of a missing file still returns `None` after exactly one open. Exclusive creation keeps its single attempt.
- R5. Lock rank ordering, lock timeout behavior and descriptor release on failure do not change.
- R6. The audit result for the sibling lock and create paths is recorded in this plan. A path that is not affected is not changed.
- R7. The evidence fixture in `test_research.py` derives its date from the UTC clock that production uses. Production freshness code does not change.
- R8. The explicit-expiry tests keep passing and still prove expiry at the threshold.

## Behavior ledger

| Behavior | Status | Observable result | Owner and coverage |
| --- | --- | --- | --- |
| Concurrent first use of a lock file | changed | Both processes get the lock in turn | `standing/location.py`, new unit and concurrency tests |
| ENOENT that persists | retained | `FileNotFoundError` after a bounded number of attempts | `standing/location.py`, new unit test |
| Symlink, foreign owner, non-regular file, group access | retained | `UnsafeLocation` | `standing/location.py`, existing and new unit tests |
| `read()` of a missing file | retained | `None`, one open | `standing/location.py`, new unit test |
| Exclusive temporary files, `publish()`, `replace()` | retained | Unchanged | `test_standing_store.py` |
| Evidence freshness threshold | retained | 7 UTC days | `recommendations/cache.py`, existing expiry tests |
| Demotion test for newer evidence | changed fixture | Passes on any calendar day | `model-settings/test_research.py` |

## Acceptance Criteria

- AC1. New unit and concurrency regression tests for `standing/location.py` prove that the bounded retry resolves the race, and still refuse symlinks (`UnsafeLocation`), foreign owners, non-regular or group-accessible files, and missing files on non-`O_CREAT` reads. The race tests fail on the baseline.
- AC2. On macOS, `test_two_processes_never_lose_an_update` passes at least 80 consecutive runs and `test_A5_two_servers_serialize_rule_writes` at least 40, with zero `FileNotFoundError`.
- AC3. `model-settings/test_research.py` and the full `model-settings` and `recommendations` suites pass with dynamic fresh dates. The explicit-expiry tests are preserved.
- AC4. `test_standing_*.py`, `test_autonomous_panel.py`, `test_autonomous_audit.py`, `model-settings` and `recommendations` pass on the final commit.
- AC5. Each test ID has a Red-to-Green proof. Security tests that already pass on the baseline are recorded as preserved behavior, not as Red.
- AC6. The change passes on Linux as well, where the race does not occur.

## Constraints

- No new dependency, no new module, no platform switch that would leave the retry untested on Linux.
- Standard library only. Python code runs with `python3 -B`.
- No change to stored formats, CLI output or the panel API.

## Open Questions

None.
