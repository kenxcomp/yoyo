# PRD: Windows Native Phase 1a — Cross-Platform OS Primitives, Core Adoption, and Windows CI (Part of #70)

- **GitHub Issue**: [#70](https://github.com/kenxcomp/yoyo/issues/70) (`https://github.com/kenxcomp/yoyo/issues/70`) — **Part of #70** (do NOT use `Closes #70`; Issue #70 remains open until Phase 4 completes)
- **Trellis Task ID**: `01-02-windows-phase1a-os-primitives`
- **Trellis Task Path**: `.trellis/tasks/01-02-windows-phase1a-os-primitives/`
- **Target Branch**: `main` (working branch: `feat/windows-phase1a-os-primitives`)
- **Review Tier**: `high-risk` (strict design review + high-risk CR loop)

---

## 1. Goal & User Scenario

Implement Phase 1a of GitHub Issue #70 (`https://github.com/kenxcomp/yoyo/issues/70`) — pure-native Windows support for `yoyo` (PowerShell + Python 3.9+ + Git, no Bash/Perl/WSL2 required). Phase 1a establishes the foundational cross-platform OS primitives package under `plugins/t3-workflow/platform_compat/`, adopts it across the core critical-path communication store and policy/test-gate/process modules, updates the `install-skills.sh` resource manifest, and introduces real GitHub Actions `windows-latest` CI so every phase is verified natively on Windows while keeping macOS/Linux behavior and security invariants zero-regression.

---

## 2. Locked Decisions (Verbatim)

1. Overall multi-phase strategy: Pure-native Windows (PowerShell + Python 3.9+ + Git only; no Bash, Perl, or WSL2 dependency) delivered in focused, independent sequential PRs (Phase 1a -> Phase 1b -> Phase 2 -> Phase 3 -> Phase 4). This PR MUST reference 'Part of #70' in the PR description and MUST NOT use 'Closes #70' (Issue #70 stays open until the final phase completes).
2. Trellis & Issue #70 bidirectional tracking (must complete BEFORE Stage 2 coding): In Stage 1, create the Trellis task card under .trellis/tasks/, record GitHub Issue #70 and its URL inside the Trellis task card (prd.md / task.json), and post a comment on GitHub Issue #70 recording the Phase 1a Trellis task ID and path so the bidirectional link is established before implementation begins.
3. Shared OS primitives layer (plugins/t3-workflow/platform_compat/, clean single-responsibility submodules <= 500 lines each, Python standard library + ctypes only, zero third-party deps):
   - File locking & atomic replacement: cross-platform exclusive/shared/non-blocking file lock (fcntl.flock on POSIX; Win32 LockFileEx / msvcrt locking on Windows) plus Windows-safe atomic file replacement with bounded retry on transient PermissionError / sharing violation.
   - Strict private path & security verification (Win32 NTFS ACL via ctypes): on Windows, inspect and verify file/directory owner SID and DACL using native Win32 Security Descriptor APIs via ctypes (tightening newly created private directories/files to current user + SYSTEM/Administrators, rejecting Everyone / Authenticated Users / Users write permissions, and rejecting unauthorized symlinks / NTFS reparse points); on macOS/Linux, preserve exact POSIX uid / 0o700 / 0o600 / O_NOFOLLOW verification semantics unchanged.
   - Process lifecycle, group termination & Apple tool gating: cross-platform process-group launch and graceful-to-force termination (setsid / start_new_session / killpg / SIGTERM->SIGKILL on POSIX; CREATE_NEW_PROCESS_GROUP + Win32 Job Object / CTRL_BREAK_EVENT / TerminateJobObject / taskkill fallback on Windows), cross-platform process liveness/identity inspection, and clean non-macOS no-op gating for Apple-only tooling (xcrun / simctl / DerivedData).
4. Core critical-path adoption scope for Phase 1a: adopt platform_compat in communication/store.py, communication/group_store.py, policy/preferences.py, policy/process_identity.py, policy/run_watch.py, policy/stale_run.py, policy/test_gate.py, policy/invocation_error.py, and policy/heavy_build.py, and add all new platform_compat/*.py files to plugins/t3-workflow/scripts/install-skills.sh so install-skills.sh --check passes.
5. Real Windows CI from Phase 1a: add .github/workflows/windows-tests.yml running the new platform_compat unit/integration tests and adapted core test suites natively on GitHub Actions windows-latest (PowerShell + Python) and cross-checking on macOS/Linux (kenxcomp/yoyo is a public repo).
6. Peer inquiry authorization: if an exclusive local resource (port, lockfile, simulator) or a missing fact blocks this task, the coordinator is authorized to ask one other active coordinator and continue with its result.

---

## 3. Non-Goals (Verbatim)

Do NOT migrate the remaining peripheral t3-workflow packages in this PR (observability, buildoutputs, inquiry, cleanup_targets, kerrigan, autonomous_audit, standing, retry, visualgate, wip, model-settings, recommendations, nativebridge, retirement, webpanel — deferred to Phase 1b); do NOT rewrite .sh/.pl/.pm scripts or write the Python installer (deferred to Phase 2); do NOT modify PreToolUse/Stop hooks or Windows ACP dispatch scripts (deferred to Phase 3); do NOT update README.md/README_CN.md Windows install docs yet (deferred to Phase 4); do NOT break any existing on-disk JSON schema or lock-file protocol format; do NOT expand scope for pre-existing unrelated baseline failures (such as ObservationIsolation test_cleanup_web.mjs on origin/main).

---

## 4. Remaining Assumptions (Verbatim)

Exact module/function API names inside plugins/t3-workflow/platform_compat/, exact Win32 ctypes struct definitions and ACL tightening edge cases (e.g. inherited vs explicit ACE handling and directory junction/reparse-point detection), and exact Python version matrix / test list in .github/workflows/windows-tests.yml are finalized during Stage 1 planning. Target CR tier for Stage 3 is high-risk.

---

## 5. Codebase Grounding & Technical Requirements

### 5.1 New `plugins/t3-workflow/platform_compat/` Package

Design a clean, modular package under `plugins/t3-workflow/platform_compat/` where every production `.py` submodule has a clear single responsibility, stays at or below 500 lines, uses **Python 3.9+ standard library + `ctypes` only** (zero third-party packages), and cleanly separates POSIX and Windows backends while exposing a unified, deterministic API:

1. **Platform detection & Apple tool gating**:
   - Canonical platform predicates (`is_windows()`, `is_macos()`, `is_linux()`, `is_posix()`).
   - Apple-only tooling gating (`is_apple_tooling_supported()` / clean non-macOS no-op helpers for `xcrun`, `simctl`, Xcode `DerivedData` paths/checks) so Windows/Linux callers never attempt to invoke macOS-only tools or fail on Apple-specific paths.
   - Cross-platform executable basename extraction (handling both `/` and `\` separators reliably regardless of host OS, including Windows `.exe`/`.cmd`/`.bat` awareness where appropriate).
2. **File locking & Windows-safe atomic replacement**:
   - Exclusive, shared, and non-blocking file locking with optional timeout/poll wait (`fcntl.flock` on POSIX; Win32 `LockFileEx` via `ctypes` with `LOCKFILE_EXCLUSIVE_LOCK` / `LOCKFILE_FAIL_IMMEDIATELY` and `UnlockFileEx` on Windows, avoiding `msvcrt.locking`'s lack of shared-lock semantics and 10-second blocking quirks).
   - Safe lock-file opening rejecting symlinks/reparse points (`O_NOFOLLOW` + `O_CLOEXEC` on POSIX; Win32 `FILE_FLAG_OPEN_REPARSE_POINT` / reparse-point check + `O_NOINHERIT` / non-inheritable handle + private ACL on Windows).
   - Windows-safe atomic file replacement (`os.replace` with bounded exponential/jittered retry on transient `PermissionError` / `WinError 5` / `WinError 32` sharing violation, preserving single-shot atomic `os.replace` semantics on POSIX and zero-leak temp-file cleanup).
   - Safe create-only immutable publication helper (handling `os.link` on POSIX and NTFS same-volume hardlink / safe fallback with existing-digest conflict verification).
3. **Strict private path, ownership & NTFS ACL verification**:
   - On POSIX (macOS/Linux): preserve **exact** existing `lstat`/non-symlink, `st_uid == os.getuid()`, `0o700` dir / `0o600` file, `(st_mode & 0o077) == 0`, and `O_NOFOLLOW` verification semantics unchanged.
   - On Windows: inspect and verify file/directory security via native Win32 Security Descriptor APIs (`advapi32.dll` / `kernel32.dll` via `ctypes`: `GetNamedSecurityInfoW` / `GetSecurityInfo`, `GetTokenInformation(TokenUser)`, `EqualSid`, `GetAclInformation`, `GetAce`, `IsWellKnownSid` / SID comparison, `GetFileAttributesW` for `FILE_ATTRIBUTE_REPARSE_POINT` covering symlinks, mount points, and NTFS directory junctions).
   - Private creation/tightening on Windows: create private directories/files and apply a protected explicit DACL (`PROTECTED_DACL_SECURITY_INFORMATION`) granting access only to current user SID + `SYSTEM` (`S-1-5-18`) + `BUILTIN\Administrators` (`S-1-5-32-544`) with inheritance disabled for sensitive paths, avoiding race windows where possible (or tightening immediately and re-verifying).
   - Strict verification on Windows:
     - Reject any symlink or NTFS reparse point / junction (`FILE_ATTRIBUTE_REPARSE_POINT`).
     - Reject if owner SID does not match current user SID (or `Administrators` when running elevated as admin, if explicitly justified and safe — design must lock the exact owner-SID policy).
     - Reject any `ACCESS_ALLOWED_ACE` granting write/modify/full/generic-write/generic-all/write-dac/write-owner permissions (and for strictly private files/dirs, read permissions where required) to untrusted principals such as `Everyone` (`S-1-1-0`), `Authenticated Users` (`S-1-5-11`), `BUILTIN\Users` (`S-1-5-32-545`), `INTERACTIVE`, or any non-owner non-privileged SID.
     - Handle inherited vs explicit ACEs and `ACCESS_DENIED_ACE` ordering cleanly and deterministically (fail-closed on unreadable/malformed security descriptors or unknown ACE structures).
4. **Process lifecycle, group termination & process identity/inspection**:
   - Cross-platform signal/termination abstractions (handling absence of `SIGKILL`, `SIGHUP`, `os.killpg`, `os.getpgrp`, `os.getsid`, `os.getuid` on Windows).
   - Process-group launch & lifecycle management:
     - POSIX: preserve `start_new_session=True`, `setsid`, `os.killpg(pgid, SIGTERM)` -> `SIGKILL`, `waitid(..., WNOWAIT)` / `kqueue`, and `_LAUNCHER` pre-start registration contract unchanged.
     - Windows: `CREATE_NEW_PROCESS_GROUP` + Win32 Job Object (`CreateJobObjectW`, `SetInformationJobObject` with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, `AssignProcessToJobObject`) for reliable process-tree containment & termination, graceful `CTRL_BREAK_EVENT` -> `TerminateJobObject` -> `taskkill /F /T /PID` fallback, and non-reaping exit observation via `WaitForSingleObject` on the process handle.
   - Cross-platform process liveness, snapshot, and start-identity inspection:
     - POSIX: preserve existing Darwin `proc_pidinfo` (`darwin-bsdinfo:`), Linux `/proc/<pid>/stat` (`linux-proc:`), `kern.boottime` / `CLOCK_BOOTTIME`, `ps -A -o ...`, and `os.kill(..., 0)` / `os.killpg(..., 0)` behavior unchanged.
     - Windows: native Win32 `ctypes` process identity (`win32-proc:` using `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetProcessTimes` creation FILETIME + boot epoch / `GetTickCount64`), process snapshot via `CreateToolhelp32Snapshot` (`Process32FirstW`/`Process32NextW`), owner SID verification, and liveness check via `GetExitCodeProcess == STILL_ACTIVE` (259) / `WaitForSingleObject(..., 0)`.
   - Cross-platform broken-pipe / closed-fd detection (unifying POSIX `EPIPE` with Windows `BrokenPipeError` / `EPIPE` / `EINVAL` / `WinError 109` / `WinError 232`).

### 5.2 Core Critical-Path Adoption (9 Target Modules)

All 9 modules below MUST adopt `platform_compat` without changing any on-disk JSON schema, lock-file format, lock rank order (`LOCK_RANKS`), or POSIX behavior:

| Module | Current POSIX-Only Dependencies | Required Phase 1a Migration |
|---|---|---|
| `plugins/t3-workflow/communication/store.py` | `fcntl.flock`, `os.getuid()`, `0o700`/`0o077`/`0o600`, `O_NOFOLLOW`, `os.replace` | Use `platform_compat` private-dir verification, non-blocking lock with timeout, and Windows-safe atomic replace. Preserve `Busy` error, `lock_rank_guard("task")`, and JSON format. |
| `plugins/t3-workflow/communication/group_store.py` | `fcntl.flock` (`wait_flock`, `state_lock`, `file_lock`), `os.getuid()`, `0o700`/`0o600`/`0o077`, `O_NOFOLLOW`/`O_CLOEXEC`, `os.chmod`, `os.replace`, `os.link` | Delegate locking, private dir/file creation & verification, atomic JSON write, and immutable create-only publish to `platform_compat`. Preserve `LOCK_RANKS`, `is_lock_busy`, and all `I-1`/`I-4`/`I-14` invariants. |
| `plugins/t3-workflow/policy/preferences.py` | `fcntl.flock`, `os.O_NOFOLLOW`, `0o700`/`0o600`, `os.replace` | Delegate strategy file locking, private dir/lock-file open, and atomic replace to `platform_compat`. Preserve strategy JSON schema and `copy_scope_layer_if_absent` semantics. |
| `plugins/t3-workflow/policy/process_identity.py` | `os.getpgrp()`, `os.getuid()`, `os.getsid()`, `os.killpg()`, `os.kill(n, 0)`, `ps -A -o ...`, Darwin `proc_pidinfo`, Linux `/proc` | Delegate OS-specific process snapshot, start identity, boot time, liveness, ownership/user identity, and group signalling/termination to `platform_compat` while preserving `System` subclassability for tests and exact macOS/Linux behavior. |
| `plugins/t3-workflow/policy/run_watch.py` | `errno.EPIPE` check in `BoundedFdWriter._work`, Apple `xcodebuild-guard` context | Use `platform_compat` broken-pipe error classification in `BoundedFdWriter._work` so closed stdout/stderr pipes on Windows behave identically to POSIX `EPIPE` without spurious `dropped` bytes; preserve all timeout, redaction, and report formats. |
| `plugins/t3-workflow/policy/stale_run.py` | `signal.SIGTERM`, `signal.SIGKILL`, `signum.name` in `_signal`/`end_group`/`outcome_of` | Replace POSIX-only `signal.SIGKILL` direct references with `platform_compat` graceful/force termination constants/helpers so `end_group` and `outcome_of` work cleanly on Windows while keeping `"SIGTERM"`/`"SIGKILL"` wire/outcome labels (`TERMINATED`/`KILLED`/`ENDED`) intact. |
| `plugins/t3-workflow/policy/test_gate.py` | `_pid_is_alive` / `_pgid_is_alive` (`os.kill`, `os.killpg`, `ps`), `record_dispatch_marker` (`mkdir(0o700)`, `os.replace`), `_run_limited` (`start_new_session=True`, `os.killpg(..., SIGKILL)`), `_atomic_write_json` (`os.replace`) | Adopt `platform_compat` for process/group liveness, private marker dir + atomic replace, bounded process-group execution/termination in `_run_limited`, and Apple-only tool gating where applicable. Preserve all gate evaluation rules and state schemas. |
| `plugins/t3-workflow/policy/invocation_error.py` | `_LAUNCHER` (`posix`, `execve`), `_Launch` (`os.pipe`, `pass_fds`, `start_new_session`, `os.set_blocking`, `select.select` on pipes, `os.killpg`), `_wait_for_end`/`_has_ended` (`waitid`/`kqueue`), `_forwarded_signals` (`SIGHUP`), `peel_command_wrappers` (`xcrun`) | Preserve exact POSIX `_Launch`/`_LAUNCHER` behavior on macOS/Linux; provide a clean Windows managed-process launcher & non-reaping exit wait + signal forwarding + Job Object group containment via `platform_compat` so `run_managed_with_tee` executes natively on Windows with `on_started`, `watch`, `on_timeout`, and live streaming. |
| `plugins/t3-workflow/policy/heavy_build.py` | `os.path.basename(words[0])`, `xcodebuild` recognition | Adopt `platform_compat` cross-platform executable basename helper and Apple-tooling awareness (preserving `heavyBuildPatterns`/`releaseBuildPatterns` matching on all OSes, and clearly specifying whether `xcodebuild` classification stays deterministic or is gated consistently with existing unit tests — design must verify existing `test_heavy_build*.py` expectations). |

### 5.3 Installer Manifest & Isolation Compliance

- Update `plugins/t3-workflow/scripts/install-skills.sh` to list every new `platform_compat/*.py` file in its resource check loop so isolated `install-skills.sh --target <tmp>` and `--check` pass.
- Update `plugins/t3-workflow/tests/test_observation_isolation.py` (`HELPER` / `EXEMPT` ClassTable) to cover every new or modified Python test class added in Phase 1a.

### 5.4 Real Windows CI (`.github/workflows/windows-tests.yml`)

- Add `.github/workflows/windows-tests.yml` triggered on `push` (to `main`) and `pull_request` (targeting `main`), plus `workflow_dispatch`.
- Must execute natively on `windows-latest` (using PowerShell `pwsh` + Python 3.9+ / matrix, NO Bash/WSL/Perl) running:
  - The new `platform_compat` unit and integration tests (real NTFS ACL tightening/verification, real symlink/junction rejection, real `LockFileEx` contention/shared/exclusive locks, real atomic replace retry, real Win32 Job Object / process tree termination, real Win32 process identity/snapshot).
  - All adapted core Python test suites that are runnable on pure-native Windows (e.g., `test_preferences`/preferences tests, `test_process_identity.py`, `test_run_watchdog_unit.py`, `test_heavy_build_unit.py`, `test_invocation_error.py`, `communication/store.py` & `group_store.py` tests, etc. — exact runnable list and any POSIX-shell-dependent test exclusions documented and verified in design).
- Must also run a POSIX cross-check job (`ubuntu-latest` and/or `macos-latest`) verifying `platform_compat` + adapted core tests + `install-skills.sh --check` on POSIX.

---

## 6. Behavior, Ownership & Test Coverage Matrix

| Behavior Area | Category | Owner Module(s) | Observable Input / Output | Existing / Planned Test Coverage |
|---|---|---|---|---|
| Cross-platform file locking & atomic replace | New + Retained | `platform_compat/` + `communication/store.py`, `communication/group_store.py`, `policy/preferences.py`, `policy/test_gate.py` | Exclusive/shared/non-blocking lock acquisition, `Busy`/`is_lock_busy` timeout on contention, atomic file replacement without corruption or temp leaks, retry on transient Windows sharing violation | Existing: `test_flow.py`, `test_groups.py`, `test_policy.py`, `test_test_gate.py`. New: `test_platform_compat_locks.py` (or unified `test_platform_compat*.py`) |
| Private path & Win32 NTFS ACL / POSIX mode verification | New + Retained | `platform_compat/` + `communication/store.py`, `communication/group_store.py`, `policy/preferences.py` | Reject symlinks/reparse points/junctions, foreign owners, and overly permissive ACLs (`Everyone`/`Users`/`Authenticated Users` write/read) on Windows; preserve exact `st_uid == getuid()`, `0o700`/`0o600`, `st_mode & 0o077 == 0`, `O_NOFOLLOW` on POSIX | Existing: `test_groups.py`, `test_flow.py`, `test_policy.py`. New: `test_platform_compat_security.py` (real POSIX + mock Win32 descriptor unit tests + real Windows CI NTFS ACL integration tests) |
| Process identity, group launch & termination | New + Retained | `platform_compat/` + `policy/process_identity.py`, `policy/stale_run.py`, `policy/invocation_error.py`, `policy/test_gate.py`, `policy/run_watch.py` | Managed process starts in isolated process group/Job Object, `observe()` returns `OWNED_LIVE`/`PROVEN_GONE`/`UNKNOWN`, `end_group()` escalates graceful -> force without crashing on missing `SIGKILL`/`SIGHUP`, broken-pipe handled cleanly | Existing: `test_process_identity.py`, `test_stale_run*.py`, `test_run_watchdog_unit.py`, `test_run_timeouts.py`, `test_invocation_error.py`, `test_test_gate.py`. New: `test_platform_compat_process.py` |
| Apple tool gating & heavy build recognition | New + Retained | `platform_compat/` + `policy/heavy_build.py`, `policy/test_gate.py` | Non-macOS cleanly gates Apple-only tool execution (`xcrun`/`simctl`/`DerivedData`) as no-op/unsupported without crashing; `heavy_build.recognize()` preserves pattern and Xcode classification behavior | Existing: `test_heavy_build_unit.py`, `test_heavy_build.py`. New: `test_platform_compat_process.py` / `test_platform_compat_unit.py` |
| Installer resource manifest & observation isolation | Retained + Updated | `scripts/install-skills.sh`, `tests/test_observation_isolation.py` | Isolated `install-skills.sh --target <tmp>` & `--check` succeed with all `platform_compat/*.py`; `test_observation_isolation.py` passes for all new/modified Python test classes | Existing: `test_install.py`, `test_observation_isolation.py` (excluding pre-existing unrelated `test_cleanup_web.mjs` failure if any) |
| Native Windows & POSIX GitHub Actions CI | New | `.github/workflows/windows-tests.yml` | Valid GitHub Actions YAML running native PowerShell + Python test suites on `windows-latest` and cross-check on POSIX | Workflow schema/YAML validation locally + real CI execution on PR |

*(No UI removal or redesign is in scope, so there are no obsolete UI layout/pixel/snapshot tests.)*

---

## 7. Observable Acceptance Criteria

1. **Bidirectional Issue #70 Tracking**: This Trellis task card records GitHub Issue #70 (`https://github.com/kenxcomp/yoyo/issues/70`) in `task.json` and `prd.md`, and a comment on GitHub Issue #70 records `01-02-windows-phase1a-os-primitives` and `.trellis/tasks/01-02-windows-phase1a-os-primitives/` prior to Stage 2 coding.
2. **Modular `platform_compat` Package**: `plugins/t3-workflow/platform_compat/` exists with focused single-responsibility submodules (`<= 500` lines each, stdlib + `ctypes` only, zero third-party deps) covering:
   - File locking (`flock` on POSIX; Win32 `LockFileEx`/`UnlockFileEx` on Windows) and atomic replace with bounded retry on transient Windows sharing/permission errors.
   - Strict private path & security verification (exact POSIX `uid`/`0o700`/`0o600`/`O_NOFOLLOW` preserved; Win32 `ctypes` owner SID + protected DACL tightening + untrusted-principal rejection + symlink/reparse-point/junction rejection on Windows).
   - Process lifecycle, process-group / Win32 Job Object launch & graceful-to-force termination, cross-platform process identity/snapshot/liveness inspection, broken-pipe classification, and Apple-only tool gating (`xcrun`/`simctl`/`DerivedData`).
3. **Zero-Regression Core Adoption**: All 9 target modules (`communication/store.py`, `communication/group_store.py`, `policy/preferences.py`, `policy/process_identity.py`, `policy/run_watch.py`, `policy/stale_run.py`, `policy/test_gate.py`, `policy/invocation_error.py`, `policy/heavy_build.py`) adopt `platform_compat` with zero on-disk schema changes, zero lock-order regressions, and zero macOS/Linux behavior regressions.
4. **Comprehensive Test Coverage**:
   - New unit & integration tests thoroughly test `platform_compat` on POSIX (live) and Windows contracts (Win32 ACL/LockFileEx/Job Object/process identity via unit tests on all OSes + live execution on Windows).
   - All adapted communication and policy test suites pass cleanly on `FINAL_SHA`.
   - `test_observation_isolation.py` ClassTable covers all new/modified Python test classes.
5. **Installer Manifest Verification**: `plugins/t3-workflow/scripts/install-skills.sh` lists all new `platform_compat/*.py` files, and isolated `install-skills.sh --target <tmp>` -> `--check` -> `--uninstall` passes cleanly.
6. **Real Windows CI Workflow**: `.github/workflows/windows-tests.yml` is committed, syntactically valid, and configured to run `platform_compat` and adapted core tests natively on `windows-latest` (PowerShell + Python, zero Bash/Perl/WSL2) alongside POSIX cross-check jobs.
7. **PR Boundary**: PR description references `Part of #70` and MUST NOT contain `Closes #70`.
