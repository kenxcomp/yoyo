# Build Output Auto-Registration, Cleanup Receipt Verification & Read-Only Disk Audit

## 1. Background

Multi-task Apple/Xcode and T3 Code workflows fill the local disk without anyone noticing. A single task can leave
about 46-57 GB of rebuildable output. The registration of build outputs is prompt discipline only, the settlement of a
task never looks at build outputs, and no command shows who holds the space.

A review of one development machine confirmed the picture. About one third of the cleaned workflow states have an
empty `ownership.buildOutputs[]`. The registered paths are spread over `/tmp`, `~/Library/Caches/<name>`,
`~/.t3/scratch/<name>`, session scratchpads and the global Xcode `DerivedData` folder, which holds several hundred
per-worktree directories.

## 2. Locked Decisions, Non-Goals and Assumptions

The three subsections below are verbatim from the approved task card. They are settled. Do not reopen them. Escalate
only if a fact in the code contradicts one of them.

### Goal & User Scenario

Real-world macOS disk diagnostics on this machine revealed that multi-task parallel Apple/Xcode and T3 Code workflows silently accumulate hundreds of GB of disk usage due to three root gaps in t3-workflow (alongside external Xcode/Simulator/agent-log growth):
1. Build output registration in ownership.buildOutputs[] currently relies purely on prompt discipline (coordinator-templates.md:126,151). In production usage (e.g. Kenotex 1.6.2 S4 and S6), tasks frequently leave ownership.buildOutputs[] empty or incomplete (~46-57 GB unregistered per task) and scatter cold build outputs across /tmp, ~/Library/Caches, ~/.t3/scratch, or global ~/Library/Developer/Xcode/DerivedData (which grows hundreds of per-worktree hash directories whenever xcodebuild runs without -derivedDataPath).
2. group-cleanup-receipt.schema.json only records removedWorktrees, deletedBranches, gitStatusClean, and diskFreeSummary — it has NO per-artifact build-output disposition, retention reasons, or reclaimed/remaining byte accounting. communication/group_receipts.py:338-375 accepts task.settle based solely on gitStatusClean == true, silently allowing settled tasks to leave tens of GB of unregistered rebuildable caches behind.
3. Users lack a safe, read-only global disk breakdown showing how much space is held by: (a) completed tasks awaiting manual QA / task.settle, (b) already-settled tasks whose host worktrees still remain on disk, (c) unregistered or orphaned build caches under managed roots, and (d) external system caches (global DerivedData count, CoreSimulator runtimes, agent logs) so they can make informed cleanup decisions without guessing.

### Locked Decisions

1. Extended Build Output Ownership Model (Backward-Compatible):
   - Extend workflow-state.schema.json and scripts/t3-workflow-state.sh ownership.buildOutputs[] entries while preserving 100% backward compatibility with existing t3-workflow-state.json files.
   - Distinguish rebuildable caches (cache) from preserved acceptance evidence (evidence) and support deterministic reuse metadata by (task, platform, role) under a managed build root convention so repeated stages/CR rounds reuse one pinned cache instead of spawning cold build directories.
2. PreToolUse Hook Auto-Registration & Warning-Mode Leakage Guard (Conservative Mode):
   - Extend t3-test-gate.py / policy/test_gate.py (PreToolUse Bash hook across Claude, Codex, and Antigravity) so when a managed workflow task executes build/test commands with explicit output flags (such as -derivedDataPath, --output-dir, --build-path, etc.), the hook idempotently auto-registers the canonical path into ownership.buildOutputs[] without blocking or breaking command execution (fail-open / best-effort on registration errors so builds never break).
   - When a managed task executes xcodebuild without an explicit -derivedDataPath (which pollutes global ~/Library/Developer/Xcode/DerivedData) or introduces an additional distinct cold build directory for the same platform/role, emit a clear, non-blocking warning message reminding the agent to reuse the registered build root (conservative mode: warn, do NOT hard-block third-party scripts).
3. Per-Artifact Cleanup Receipt & Hard settle-cleanup Verification:
   - Extend references/group-cleanup-receipt.schema.json (backward-compatible with previously persisted v1 receipts lacking the new optional/versioned fields) and communication/group_receipts.py + skills/t3-task-cleanup/SKILL.md:
     * Record per-artifact dispositions (deleted, already_absent, retained) with retention reason and reclaimed/remaining byte counts.
     * In settle-cleanup (group_receipts.py), reconcile the cleanup receipt against ownership.buildOutputs[] AND scan the task's managed scratch/build roots (when present and provably owned by that task) for large unexplained leftover caches (e.g. >= 50 MB unregistered rebuildable build dirs).
     * Never silently skip unexplained large leftovers or uncleaned registered cache entries: fail/warn explicitly requiring disposition (delete or explicitly retain with reason, e.g. evidence or active lock/concurrency).
     * Strictly preserve existing exclusivity/lock checks, evidence retention boundaries, and never touch unowned paths or active/unsettled tasks.
4. Read-Only Cross-Task / Cross-Repo Disk Audit CLI (t3-flow.py disk-audit):
   - Add a strictly read-only, zero-deletion, zero-lock-mutation subcommand (t3-flow.py disk-audit [--json]) that reports a clear local disk ledger covering:
     (a) Completed/delivered tasks awaiting manual QA (not yet settled) and their registered/managed output sizes;
     (b) Already-settled tasks whose host worktrees still exist on disk and their sizes;
     (c) Registered active/retained build outputs and unexplained orphaned caches inside managed task scratch/cache roots;
     (d) Summary counts/sizes of external large consumers (e.g. global Xcode DerivedData directory count/age, CoreSimulator devices/runtimes, ~/.t3/userdata, ~/.claude, ~/.codex) strictly as read-only advisory metrics.
   - Must stay fast and bounded (never hang indefinitely on huge unrelated directories; handle missing/unreadable dirs fail-soft).
5. Documentation & Regression Coverage:
   - Update affected workflow docs (skills/t3-task-cleanup/SKILL.md, references/coordinator-templates.md, references/communication.md, and relevant sections in README.md / README_CN.md / plugins/t3-workflow/README.md / plugins/t3-workflow/README_CN.md).
   - Add thorough unit and contract regression tests covering: S4 scenario (settled task with unregistered large cache caught instead of silently skipped), S6 scenario (empty ownership.buildOutputs[] with managed build dirs flagged/caught), PreToolUse hook auto-registration & missing -derivedDataPath warning, evidence vs rebuildable cache separation, concurrent occupancy / lock retention safety, backward compatibility with existing v1 workflow-state and cleanup receipt JSONs, and disk-audit read-only output accuracy.

### Non-Goals

- NEVER auto-delete global ~/Library/Developer/Xcode/DerivedData, CoreSimulator runtimes/devices, ~/.claude, ~/.codex, ~/.t3/userdata, unsettled tasks awaiting manual acceptance, or any path whose exclusive ownership by the settling task cannot be proven.
- Do NOT auto-delete archived host worktrees during task.settle (only surface settled leftover host worktrees in read-only disk-audit for human decision).
- Do NOT break backward compatibility with existing on-disk t3-workflow-state.json or historical cleanup-*.json receipts.
- Do NOT touch plugins/t3-workflow/kerrigan/ (in-flight parallel task feat/t3-kerrigan-hub owns that subsystem).

### Remaining Assumptions

- Keep modules cohesive and cleanly scoped (<= ~500 lines per new production file; avoid bloating already-large files like policy/test_gate.py or communication/group_receipts.py by extracting small cohesive helpers where appropriate).
- Peer inquiry authorization: authorized to use the peer-inquiry protocol if a local resource or peer fact blocks execution.

## 3. Verified Facts (paths relative to `plugins/t3-workflow/`)

State file
- `ownership.buildOutputs[]` rows have exactly `path`, `kind` (`derived-data|test-output|other`) and `disposition`
  (`active|cleaned|retained`): `references/workflow-state.schema.json:289`. The Perl validator `$validate_bo_ast`
  rejects every other key (`scripts/t3-workflow-state.sh:535`), so a published older version refuses a state file that
  holds new keys. Every `patch`, `upsert-*` and gate command validates the whole file.
- `upsert-build-output` replaces the row with the same `path` string (`scripts/t3-workflow-state.sh:1102`). A repeated
  registration would therefore turn a `cleaned` or `retained` row back to the submitted value and drop fields.
- Readers of the rows: `communication/state.py:226` (stage card), `retirement/plan.py:242`, `retirement/preflight.py:483`,
  `inquiry/gates.py:130`, `benchmarks/fixtures.py:66`.
- `retirement/gitfacts.py` `same_manifest` allows a cleanup to change only `disposition` of a row, and `input_digest`
  covers the whole ownership block. New rows or fields written during a cleanup make a confirmed retirement refuse.

Hook
- `scripts/t3-test-gate.py` `cmd_hook` parses the harness input, calls `test_gate.evaluate_command` and prints
  `format_hook_response`. The allowed response is `{}` for Claude and Antigravity and empty for Codex. It never emits an
  explicit approval, so that normal permission prompts stay.
- `test_gate.expand_commands` already yields each shell segment with working directory, tokens and environment.
- `discover_context` returns None for the stages `completed` and `cleaned-up`, resolves a delegate worktree to the state
  file of its host, and reads files without locks. Registration from a delegate must go to the state file of the host.
- `policy/test_gate.py` has 3531 lines and `communication/group_receipts.py` has 612.
- Claude Code accepts, with exit code 0 and no `permissionDecision`, a top-level `systemMessage` (shown to the user) and
  `hookSpecificOutput.additionalContext` (given to the model) on PreToolUse. The Codex documentation describes the same two
  fields. It reports a hook run with an unsupported field as failed and continues the call. No channel for a non-blocking
  message is known for Antigravity. The implementation has to verify each channel and must not emit a decision to get one.

Settlement
- `settle_cleanup` (`communication/group_receipts.py:321`) runs under the exclusive group lock, in two calls: the first
  persists `organizePending`, the second (`--confirm-organized`) closes the task. Other processes wait at most 5 seconds
  for that lock, so an unbounded directory scan must not run inside it.
- `write_cleanup_receipt` is idempotent by content and forbids an overwrite once settlement has started.
- `contracts.validate` implements a subset of JSON Schema. Check which keywords it supports before using them.
- Transport modes are `local-v2`, `local-direct-legacy`, `remote-legacy` and `non-shared-legacy`. The files of a
  remote task are not on this machine.
- `retirement/facts.py:345` validates stored cleanup receipts. The receipt of a retirement without a group is a separate
  JSON object in `skills/t3-task-cleanup/SKILL.md`.
- Existing lock convention of a build root: a non-blocking probe of `<root>/.kenotex-runner.lock`, and a check that no live
  process uses the path (`skills/t3-task-cleanup/SKILL.md`, step 4b).

Audit
- There is no registry of repositories. Host worktrees live in `~/.t3/worktrees/<repo>/<name>`, and their `.git` file
  points to `<git-common-dir>/worktrees/<id>`, which holds `t3-workflow-state.json`. Group records are in
  `<git-common-dir>/t3-project-groups-v1/groups/*.json`, flow records in `<git-common-dir>/t3-flow-v1/`.
- Lock-free or fail-soft readers already exist in `communication/drift.py`, `retirement/gitfacts.py` and `crossrepo/`.
  `retirement/gitfacts.py` shows how to run Git without index refresh, fsmonitor or lazy fetch.

Distribution
- `scripts/install-skills.sh` lists every required production file and `tests/test_install.py` checks it. New modules must
  be added there.
- The branch `feat/t3-kerrigan-hub` also edits `install-skills.sh`, `group_cli.py`, `group_store.py`, `groups.py`,
  `store.py`, the plugin READMEs and `test_install.py`. Keep edits in these files small and local.

## 4. Requirements

### R1 Ownership model
- R1.1 A row can say whether it is a rebuildable `cache` or preserved `evidence`, and carry the reuse metadata platform and
  role. The new fields are optional. A row without them is valid and is never rewritten merely by being read.
- R1.2 One documented rule gives the managed build root of a task and the pinned directory for a (platform, role) in it.
  It is deterministic, collision-free between tasks and repositories, outside every Git working tree, and available from a
  command, so that agents do not build the path themselves.
- R1.3 Ownership of a managed root by a task is provable from data on disk. A name alone is not proof.
- R1.4 A repeated registration is idempotent. It never reopens a `cleaned` or `retained` row silently, never turns evidence
  into cache, and never drops fields.
- R1.5 Define what happens when a path registered as `cleaned` is built into again.

### R2 Hook
- R2.1 For a managed task, an allowed build or test command with an explicit output flag registers the canonical path. Cover at
  least `-derivedDataPath`, `--output-dir`, `--build-path` and `--scratch-path`, in the `--flag value` and `--flag=value`
  forms where the tool accepts them, relative paths against the effective directory of the segment, and paths that do not
  exist yet.
- R2.2 Registration never blocks, delays noticeably, changes the exit code of, or breaks a command. Every error is swallowed
  for the command, and the time limit is explicit.
- R2.3 Unsafe targets are never registered as deletable: `/`, the home folder, a repository or worktree root, the global
  `DerivedData` folder itself, and paths that contain them. State how a value that needs shell expansion is handled.
- R2.4 A build with `xcodebuild` without `-derivedDataPath` gives one clear warning that names the pinned directory to
  use. Read-only calls such as `-version`, `-list` and `-showBuildSettings` give none.
- R2.5 A second distinct directory for the same platform and role gives a warning that names the registered one.
- R2.6 A warning never contains an approval or a denial. The decision of the gate for the same command is unchanged.
- R2.7 Unmanaged workspaces see no change at all.

### R3 Receipt and settlement
- R3.1 A receipt can list each build output with disposition, retention reason, and reclaimed and remaining bytes. Old
  receipts stay valid and readable, and a settlement that is already finished or pending stays as it is.
- R3.2 The first `settle-cleanup` call refuses when a registered cache has no disposition, when a receipt claims `deleted`
  or `already_absent` for a path that still exists, when a retained entry has no reason, or when a proven managed root
  holds an unexplained directory of at least 50 MB. The answer lists every path with its size and the possible next steps.
- R3.3 The refusal is recoverable: the Worker can correct the receipt, and the same command then settles. State exactly how the
  Dispatcher and the Worker proceed, also when the receipt comes from an older plugin version.
- R3.4 Evidence is never required to be deleted. A busy or locked cache is a valid reason to retain.
- R3.5 The settlement deletes nothing. It reads only paths that are registered by, or proven to belong to, this task.
- R3.6 Scans are bounded and run outside the group lock. An incomplete scan is reported as such, never as clean.
- R3.7 Define the behavior for remote tasks, missing worktrees, missing or damaged workflow states, and Coordinator retirement.

### R4 Disk audit
- R4.1 `t3-flow.py disk-audit [--json]` reports the categories (a) to (d) across tasks and repositories. The text form is
  readable for a person, and the JSON form has a documented, versioned shape.
- R4.2 It creates, changes and deletes nothing: no lock files, no access that rewrites an index, no state migration.
- R4.3 It has a total time limit and limits per root. Partial results are marked and say what is missing. Symlinks are not
  followed out of a root, hard links are not counted twice, and sizes are allocated bytes.
- R4.4 Damaged records, foreign files and unreadable folders give a note for that item only.
- R4.5 Each byte is attributed to one row in the totals, or overlaps are stated.

### R5 Documentation and tests
- R5.1 The documents named in locked decision 5 describe the behavior as built, in English and Chinese where a pair exists.
- R5.2 Tests use temporary homes and repositories. They never read or change real user folders.

## 5. Behavior Coverage

| Behavior | Kind | Observable result | Owner |
| --- | --- | --- | --- |
| Gate decisions for tests | retained | All existing `test_test_gate` cases stay green | hook |
| Registration by hand with three fields | retained | `upsert-build-output` accepts the old form | state script |
| Old state files and receipts | retained | Valid without migration | state script, receipts |
| Two-step settlement and idempotent replay | retained | Existing settlement, sidebar, cross-repo and retirement tests stay green, or the plan names each fixture that must change and why | receipts |
| Retirement manifest comparison | retained | A normal cleanup never causes a false `ownership` drift | retirement |
| Silent settlement with unexplained large output | retired on purpose | Refusal with a list (S4, S6) | receipts |
| Automatic registration and warnings | new | R2 | hook |
| Disk audit | new | R4 | audit |

## 6. Acceptance Criteria

- AC1 Schema and state script accept old and new rows, reject invalid ones, and keep a finished row on repeated registration.
- AC2 The hook registers the canonical path from a host worktree and from a delegate worktree, in all three harness formats.
- AC3 The hook warns for the missing `-derivedDataPath` and for a second directory, and the command stays undecided.
- AC4 With a locked, damaged, read-only or slow state file the command still runs unchanged.
- AC5 S4: an unregistered directory of at least 50 MB in a proven managed root stops the settlement and is named.
- AC6 S6: an empty `buildOutputs[]` with managed build directories stops the settlement and is named.
- AC7 Evidence, locked and busy outputs can be retained with a reason, and nothing is deleted by the settlement.
- AC8 Historical receipts and finished settlements are accepted unchanged.
- AC9 The audit reports correct sizes for fixtures of all four categories, and a snapshot of the fixture tree before and
  after is identical, including modification times and lock files.
- AC10 The audit returns within its time limit on a tree that is too large, and marks the result as partial.
- AC11 The existing regression suites named in `CLAUDE.md` pass, and the installer check knows every new file.

## 7. Open Technical Questions for the Design

1. Location and proof of the managed root, and how existing free-form roots with registered children are treated.
2. How the hook writes within a short time limit when another process holds the state lock.
3. Which part of the check belongs in `cleanup-receipt`, which in `settle-cleanup`, and what a second call checks again.
4. How a receipt shows that it was written by a Worker that knows the new fields.
5. Whether outputs of builds after the stage `completed` (manual testing before settlement) need to be registered, given that
   `discover_context` releases the worktree in this stage.
