# Initial design: standing lock creation race and expired research fixture

Paths are relative to `plugins/t3-workflow/` unless they start with `.trellis`.

## 1. Outcome

- Several processes can create the same standing lock file at the same time, and each of them gets the lock in turn.
- The evidence demotion test passes on any calendar day.
- Only three files change: `standing/location.py`, `tests/test_standing_store.py` and `model-settings/test_research.py`.

## 2. Cause

**Lock race.** `Directory.lock()` opens its file with `O_RDWR|O_CREAT` relative to a directory descriptor (`standing/location.py:194`, through `:118`). When several processes create the same name this way, macOS can report ENOENT to the losers. `FileNotFoundError` is an `OSError`, so it passes the panel's `ValueError` translation (`autonomous_audit/panel.py:163`) and becomes status 500 (`webpanel/loopback.py:99`). The standing CLI reports it as a refusal (`scripts/t3-standing.py:198`).

**Fixture.** `model-settings/test_research.py:223` contains `day = "2026-12-18"`. `cache.activate` refuses evidence that is seven UTC days old (`recommendations/cache.py:18`, `:42`, `:281`).

## 3. Lock fix

Add one constant next to `_FILE_FLAGS` and put a bounded loop around the `os.open` call in `Directory._open_file`.

```python
# macOS can report ENOENT to the losers when processes create the same name relative to a directory descriptor
# without O_EXCL. The next attempt finds the winner's file. A removed directory keeps failing, hence the bound.
_CREATE_ATTEMPTS = 5
```

```python
def _open_file(self, name, flags):
    shared_create = (flags & (os.O_CREAT | os.O_EXCL)) == os.O_CREAT
    remaining = _CREATE_ATTEMPTS if shared_create else 1
    while True:
        remaining -= 1
        try:
            fd = os.open(name, flags | _FILE_FLAGS, 0o600, dir_fd=self.fd)
            break
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UnsafeLocation(f"{name} is a symlink") from exc
            if exc.errno != errno.ENOENT or not remaining:
                raise
    # The existing fstat, owner, type and mode block follows unchanged.
```

- Five is the total number of attempts. It is a safety margin: no probe needed more than two, with up to 24 processes.
- There is no sleep, platform check, helper function or caller option.
- `lock()`, `read()`, `_temporary()`, `open_directory()` and `_open_child()` do not change.

### Results by event

| Event | Result |
| --- | --- |
| Another process creates the file first | A later attempt opens the same inode, and `wait_flock` serializes the holders |
| The open directory was removed | ENOENT on all five attempts, then `FileNotFoundError` |
| A symlink is present, or appears between attempts | `UnsafeLocation`, with no further attempt |
| An unsafe file appears between attempts | The descriptor checks refuse it and close the descriptor |
| Any other open error | Raised unchanged after that attempt |
| A process dies after creating the file | The empty `0600` file is reused, and the kernel releases its `flock` |
| The lock is busy | Unchanged timeout, which still starts after the open |

The retry ends before any rule, confirmation or receipt is read or written, so it cannot repeat a change. When two panel saves carry the same digest, one gets 200 and the other gets the intended 409 with fresh state.

## 4. Fixture fix

In `test_activating_newer_evidence_marks_stale_profile_demoted_without_dropping_guards`, replace the literal:

```python
day = cache.today().isoformat()
```

The test already imports `cache`, and `cache.today` is the clock that `status()` uses. `asOf` and all three source dates keep sharing this one value. If midnight UTC passes during the test, the evidence is one day old and still valid. Production code does not change.

## Invariants

- **I-1 Same request.** Every attempt uses the same name, flags, mode and `dir_fd`. No attempt drops `O_NOFOLLOW` or resolves a path.
- **I-2 Narrow retry.** Only ENOENT from an open with `O_CREAT` and without `O_EXCL` is retried, up to `_CREATE_ATTEMPTS` attempts in total.
- **I-3 Honest failure.** When the attempts run out, the caller sees the original `FileNotFoundError`.
- **I-4 Symlinks are final.** ELOOP becomes `UnsafeLocation` on the attempt that reports it and is never retried.
- **I-5 Checked descriptor.** The owner, regular-file and private-mode checks run once, on the descriptor that is returned. A refusal closes it and is not retried.
- **I-6 Single attempts.** A missing `read()` returns `None` after one open. Exclusive creation opens once.
- **I-7 Lock discipline.** Rank order, timeouts, descriptor release and rank-stack cleanup do not change. `flock` on the file's inode stays the only mutual-exclusion authority.
- **I-8 Freshness policy.** The seven-day threshold, the UTC clock and the explicit-expiry tests do not change.

## 5. Callers and audit record (R6)

**Users of `Directory.lock`, all fixed by this change**

- `standing/store.py:119`: `rules.lock`, for rule writes and new authorizations
- `standing/context.py:116`: the group session slot, which `scripts/t3-autonomous-state.sh:522` also creates by path
- `autonomous_audit/confirmations.py:61`: the confirmation lock of a session

**Audited and left unchanged**

| Path | Reason |
| --- | --- |
| `standing/location.py:142`, `:154` | Read-only open; exclusive create |
| `standing/location.py:83`, `autonomous_audit/archive.py:163` | Directory opens without `O_CREAT` |
| `standing/context.py:227`, `communication/store.py:76`, `communication/group_store.py:255` | No `dir_fd` |
| `model-settings/settings.py:360`, `policy/preferences.py:112`, `:174`, `recommendations/cache.py:108`, `:204` | No `dir_fd` |
| `retirement/ledger.py:59`, `retry/store.py:172`, `retry/snapshots.py:304` | No `dir_fd` |
| `policy/stop_guard.py:88`, `retirement/evidence.py:361`, `scripts/t3-insights.py:131` | `O_EXCL` |
| `scripts/t3-autonomous-state.sh:522`, `scripts/t3-workflow-state.sh:84` | Perl `sysopen` by path |

The PRD measured absolute paths only. A probe during judging also covered bare and nested relative paths without `dir_fd`: four processes on 3000 names had no ENOENT. A relative `T3_AUTONOMOUS_STATE_DIR` therefore needs no change in the shell lock.

**Dates left unchanged**

- `model-settings/test_personal_feedback.py:465` is in a receipt that must be rejected for duplicate targets.
- `recommendations/test_recommendations.py:175` uses `9999-01-01` as a deliberate future date.
- `references/recommend-example.json` holds old dates, and the activating tests override `asOf`.
- Other fresh fixtures already use the live clock. The explicit-expiry tests patch it.

## 6. Tests

Add T1 to T11 to `LocationTest` in `tests/test_standing_store.py`.

`location.os` is the global `os` module. Install the `os.open` wrapper only after the directory is open, count only calls with the target name (for T7, the `.tmp-` prefix) and that directory's `dir_fd`, and delegate all other calls to the real function.

| ID | Case | Expected result | Baseline |
| --- | --- | --- | --- |
| T1 | One ENOENT, then the real open | Lock is held after two opens with equal name, flags, mode and `dir_fd` | Red |
| T2 | Persistent ENOENT | `FileNotFoundError` after exactly `_CREATE_ATTEMPTS` opens; a normal lock of the same rank then succeeds | Red (count) |
| T3 | ENOENT, then a symlink appears | `UnsafeLocation` after two opens; the link target is untouched | Red |
| T4 | ENOENT, then a `0644` file appears | `UnsafeLocation` after two opens; descriptor closed | Red |
| T5 | Real removed directory, no mock | `FileNotFoundError` | Preserved |
| T6 | `read()` of a missing file | `None` after one open | Preserved |
| T7 | Exclusive create with injected ENOENT | `FileNotFoundError` after one open | Preserved |
| T8 | Live symlink, dangling symlink, FIFO with mode `0600`, mode `0644`, foreign owner | `UnsafeLocation` after one open; every opened descriptor closed | Preserved |
| T9 | Native two-process race | No error, and equal inodes for each name | Red on macOS |
| T10 | Injected EACCES and one other error that is neither ENOENT nor ELOOP | The same error after one open | Preserved |
| T11 | Rank violation; busy lock with a short timeout | `ValueError`; no open for the violation, descriptor closed after the timeout | Preserved |

For the foreign owner in T8, patch `getuid` after the directory is open. Otherwise the directory check refuses first.

**T9 procedure**

1. Start two child processes that open the same directory.
2. For each of about 40 fresh names, the parent sends a line to both children. Each child takes and releases the lock, then reports the inode or the error.
3. The parent waits for both answers before it sends the next name. All waits are bounded, and cleanup always ends the children.

The handshake before every name is required. A busy lock sleeps 50 ms (`communication/group_store.py:75`), so children that share only a start signal drift apart. On the baseline, such a loop had no failure in one of three trial runs, while the handshake version failed for 37 to 39 of 40 names in all three.

**Fixture.** The demotion test is Red on the baseline with `Expired evidence` and turns Green. The expiry tests at `model-settings/test_profiles.py:150`, `:268`, `:457` and `recommendations/test_recommendations.py:208` stay as they are.

## 7. Verification

Run on the final commit from the repository root. The suites are independent and can run in parallel.

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_standing_*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_autonomous_panel.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_autonomous_audit.py'
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
```

- On macOS, run `test_two_processes_never_lose_an_update` 80 times in a row and `test_A5_two_servers_serialize_rule_writes` 40 times in a row. Stop at the first failure. These loops are evidence and are not added to the suite.
- Use a real Git checkout with full history. `test_standing_groups.py` runs `git archive` on an older commit and fails in a plain copy.
- Run the new location tests and the five suites on Linux. The repository has no CI configuration, and no container runtime answered on the judging host, so this run must be arranged. If it cannot be done, report AC6 as not verified.

**Evidence so far.** The loop above was tried on a scratch copy on macOS. The two stress tests passed 80 of 80 and 40 of 40. The panel and audit suites passed. The standing suites passed except for two `test_standing_groups.py` tests that need the Git history missing from the copy. This does not replace verification of the final commit.

## 8. Acceptance criteria

| Criterion | Covered by |
| --- | --- |
| AC1 | T1 to T4 and T9 prove the bounded retry and fail on the baseline; T5 to T8 and T10 prove the refusals and single attempts |
| AC2 | The 80-run and 40-run macOS loops |
| AC3 | The fixture change, both evidence suites and the unchanged expiry tests |
| AC4 | The five suite commands on the final commit |
| AC5 | The baseline column in section 6, recorded per test ID with the actual result |
| AC6 | The Linux run; T1 to T4 exercise the retry there because it has no platform switch |

Requirements: R1 by T1 and T9; R2 by T2 and T10; R3 by T1, T3, T4 and T8; R4 by T6 and T7; R5 by T2 and T11; R6 by section 5; R7 and R8 by sections 4 and 6.

## 9. Implementation order

1. Record the baseline: the failing demotion test and the failure rates of the two concurrency tests on macOS.
2. Add T1 to T11 and record each baseline result as Red or preserved.
3. Add the constant, its comment and the loop. Turn the Red tests Green.
4. Commit the lock fix with its tests.
5. Change the fixture date, run both evidence suites and commit separately.
6. Run the verification in section 7 on the final commit.
7. Open the PR against `main` without auto-merge, and include the audit from section 5.

## 10. Compatibility and rollback

- No stored format, file name, mode, CLI output or panel API changes. Existing lock files open on the first attempt.
- Old and new processes lock the same inode. A panel server that is already running needs a restart to gain the fix.
- Each commit can be reverted alone. Reverting the lock fix brings back the race but leaves no data to repair.
- Do not delete lock files during a rollback. A process may still hold the old inode while later processes lock a new one.

## 11. Remaining risk

Recovery on the next attempt is observed kernel behavior, not a guarantee. It was measured on Darwin 27.4.0 with APFS. If the attempts ever run out while the directory still exists, capture the case and diagnose it again instead of raising the bound. An exclusive-create protocol would be the next option. It needs a PRD change, because R3 requires equal flags, and separate symlink handling, because `O_EXCL` reports EEXIST for a symlink.
