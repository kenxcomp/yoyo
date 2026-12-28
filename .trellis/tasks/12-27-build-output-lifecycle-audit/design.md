# Build Output Registration, Settlement Verification and Read-Only Disk Audit: Initial Design

Paths are relative to `plugins/t3-workflow/` unless stated otherwise. No test suite was run for this design, so statements about test impact are predictions.

## 1. Outcome

- Each task has one registry of build outputs, `ownership.buildOutputs[]`, and one managed location whose ownership is provable on disk.
- The hook fills the registry without affecting command decisions.
- Settlement compares registry, receipt and disk before it takes the group lock. It refuses unexplained large leftovers in a recoverable way.
- `t3-flow.py disk-audit` reads the same facts and changes nothing.

### Facts that shape the design

| Fact | Consequence |
|---|---|
| `fingerprint` covers all of `ownership` (`communication/state.py:41`) and is compared at stage transitions and plan approval | A hook write could void a valid approval. Hook rows need a narrow exclusion |
| `same_manifest` allows only `disposition` to change (`retirement/gitfacts.py:186-190`) | The retention reason belongs in the receipt, not in the row |
| Retirement counts exactly the known cleanup runs (`retirement/plan.py:336-338`) | A correction run must be recorded and counted |
| Sidebar and inquiry require the latest run to be the bound run (`sidebar/archive.py:146`, `inquiry/gates.py:184`) | A correction run must be rebound |
| `remote-legacy` also covers a repository on this machine (`crossrepo/guard.py:73,98`) | The transport mode alone does not decide whether files are checkable |
| `T3_WF_LOCK_HELD` skips the state lock (`scripts/t3-workflow-state.sh:1719`) | The hook must clean the environment of its state write |
| The Stop guard accepts any receipt with the command ID (`policy/stop_debt.py:104`) | A refused receipt must leave the active receipt file |
| Only the Dispatcher may write a `remote-legacy` receipt, after the Worker run has ended (`communication/group_receipts.py:268`) | Findings must never prevent the receipt from being stored |
| `policy/test_gate.py:1577` allows the test wrapper without looking at the wrapped command | Wrapped commands are observed by the wrapper itself |
| `inquiry/gates.py:130` and `retirement/preflight.py:483` read the disposition of every row | No row may stay `active` after a settlement |

## Invariants

- **I-1** The hook, settlement and audit never delete build output. Only the cleanup Worker deletes.
- **I-2** Registration and warnings never change an allow or deny decision, an exit code, or the command.
- **I-3** `scripts/t3-workflow-state.sh` is the only writer of the workflow state.
- **I-4** No directory is measured while a group, receipt or state lock is held.
- **I-5** Settlement reads only paths that are registered by the task or lie in its proven managed root.
- **I-6** Neither a name nor an observed command is proof of ownership. A registered child never proves or explains its parent or siblings. A marker allows a scan and never a deletion.
- **I-7** A finished row is reopened only explicitly. Evidence never becomes cache. Omitted fields are never dropped.
- **I-8** `verified` requires a complete check with a managed root that is either proven and fully scanned, or absent. Everything else is reported as such.
- **I-9** Old states and receipts stay valid. Pending and finished settlements are not checked again.
- **I-10** The audit creates, changes and locks nothing.
- **I-11** Every correction run is recorded, and archive, retirement and inquiry see the last bound run. Refused receipts stay stored, and a summary of the cleanup uses all of its receipts.
- **I-12** The active receipt file of a cleanup command never holds a receipt of an earlier attempt, at no moment that a reader can observe. A cleanup wake is sent only for the active receipt.
- **I-13** A settlement is based on the registry that is current when it is committed, and a registration changes only the state generation that it was observed for.
- **I-14** After a verified settlement, the disposition of every row agrees with the disk.
- **I-15** Hook, wrapper and `build-root` find their task with the same lookup.
- **I-16** Every valid registry reaches an accepted settlement or an explicit `unverified` result in a finite number of steps.
- **I-17** Which directory is suggested for reuse never depends on, or changes, what may be deleted.
- **I-18** The audit reports a worktree as settled only if a settled intent names the generation of its current state on this machine.
- **I-19** A registered path is the path that the command receives. If that cannot be shown, nothing is registered.

## 2. Structure

New package `buildoutputs/`, each file under 500 lines:

| Module | Responsibility |
|---|---|
| `paths.py` | Managed root, marker, canonical paths, protected targets, key of an output |
| `shell.py` | Shell text to the commands that reach a tool, with their words and directory. Everything outside a small part of the language makes the text unreadable |
| `detect.py` | One command to output observations, without side effects |
| `register.py` | Bounded state write and warnings, for hook, wrapper and `build-root` |
| `scan.py` | Allocated sizes in a supervised child process |
| `reconcile.py` | Registry, receipt and disk to findings, and the deletion verdict per row |
| `audit.py`, `audit_text.py` | Discovery, attribution and rendering |

The state machine of the correction goes into a new `communication/cleanup_correction.py`, because `group_receipts.py` already has 612 lines.

The package does not import `policy`. Hook, wrapper and `t3-flow.py build-root` call `discover_context` and pass its result to one function, `register.output_context`. It returns this context, or the result of the lookup in 4.4 for a completed host. There is no service, plugin interface or additional store. Only the start of a cleanup leaves one small mark in its worktree (4.4).

| Fact | Owner |
|---|---|
| Which outputs belong to the task | `ownership.buildOutputs[]` |
| What cleanup did, and why something was kept | Cleanup receipt |
| Whether settlement accepted it | Group record |
| Existence and size | Disk, always read again |

## 3. Ownership model (R1)

### 3.1 Row

`path`, `kind` and `disposition` stay required and keep their values. New optional keys:

| Key | Values |
|---|---|
| `class` | `cache` or `evidence` |
| `platform`, `role` | Lowercase slug `[a-z0-9][a-z0-9-]{0,47}`, given together |
| `source` | `hook`, written only by `--if-absent` |

The state gets one optional top-level key `buildRootId` (32 hexadecimal digits, random). `schemaVersion` stays 1. The JSON Schema and the Perl validator change together. A row without `class` is unclassified. Reading never rewrites a row.

### 3.2 `upsert-build-output`

- Rows match by canonical path. The stored spelling and array order stay. Older states can hold several spellings of one path. A manual call then changes every matching row by the same rules, so that each can leave `active` (I-16). For the hook they are a no-op.
- The write merges: omitted optional fields keep their value. An unchanged result writes nothing, including `updatedAt`.
- `active` on a `cleaned` or `retained` row leaves the row unchanged, exits 0 and reports the preserved status. `--reopen` is the only way back to `active`.
- `evidence` to `cache` exits 2. `cache` to `evidence` is allowed.
- `--if-absent` adds a missing row and never touches an existing one. With it, and for every call that gives the expected values, the script refuses under the state lock the stage `cleaned-up`, a completed state with the mark of a started cleanup (4.4) and a state whose `createdAt` or `buildRootId` differs from the expected values of the caller.
- `init` writes a new random `buildRootId` into every new state, also with `--force`, and never takes one from its input. This ID, and no time value, identifies a generation of the state.
- **Foreign roots:** a **new** row below `~/.t3/scratch/build/v1` must lie in the root with the `buildRootId` of this state, for every caller and class. Symlinks are resolved first. A row that this state already has can always be changed by the normal rules, for example to `retained` after a renewal (3.3). Only `--reopen` outside the current root is refused.
- A manual call may not set `source`. A manual change of `kind`, `class`, `platform` or `role`, and every reopen, removes it. A change of `disposition` keeps it, because `same_manifest` allows nothing else to change during a cleanup.
- `T3_WF_LOCK_WAIT_MS` makes the state lock retry `LOCK_NB` until a deadline and then exit with a distinct code. Without it, the current blocking behavior stays.

A second new command, `ensure-build-root-id`, writes `buildRootId` once into a state from an older version and otherwise returns the stored value. It has the same conditions as `--if-absent`, so a delayed call cannot give an ID to a replacement. `patch` cannot change the key.

**Rebuild into a `cleaned` path (R1.5):** the row does not change. The hook warns and names `--reopen`. Settlement trusts the disk and refuses while the path exists and the row does not say `retained`. `cleaned` to `retained` is a normal change of the disposition.

### 3.3 Managed root

```text
~/.t3/scratch/build/v1/<repo-slug>-<repo-digest>/<buildRootId>/
    .t3-build-root.json
    <platform>__<role>/
```

- The path is a function of the state. `buildRootId` is random and comes from `init`, or from the first use for a state from an older version. A new generation has a new ID, so it can never compute the root of an earlier one, whatever its timestamps are. A state without an ID has no managed root.
- The order is: ID in the state, folder, marker. Nobody is told a path before the marker exists.
- The marker is a `0600` file created with `O_EXCL`. It holds the format version, the ID, the state Git directory, `worktreeRoot` and `taskBranch`.
- `HOME` is resolved with `realpath` first, as in `standing/location.py`. Below it, every component is opened with `O_NOFOLLOW`. There is no environment override. Tests set `HOME`.
- **Proof** requires all of these: the path computed from the state, a marker with equal values, the same uid, no symlink below the resolved home, and a location outside every Git working tree.

`t3-flow.py build-root --platform P --role R [--kind K] [--class C]` creates ID, root and marker, registers the row in the state of the host worktree, also when a delegate calls it, and prints the path. Defaults are `derived-data` and `cache`. Repeated calls return the same path. It has the same lookup and lifecycle conditions as the hook (4.4), so the command named in a warning works wherever the warning appears.

| Found at the computed path | `build-root` |
|---|---|
| Nothing, or an empty folder without a marker | Creates what is missing |
| A proven root | Continues |
| Anything else | Refuses and names `--renew`. It never adopts the content |
| A folder of the key that is, contains or lies in registered evidence | Refuses a cache in it and names another role |
| A folder of the key that a symlink leads out of the root | Refuses it |
| A folder whose row is `cleaned` or `retained` | Creates nothing and names `--reopen` |

`build-root` registers a folder before it creates it, so no folder exists without its row. It then decides by what is committed: if another process has finished the row in the meantime, it names `--reopen`, and if another process has registered evidence in the same place, a cache request is refused. The hook also reads the state again after its write and warns if the row is `cleaned` by then.

`--renew` writes a new ID and registers the old root as an unclassified row, so settlement still asks for an explanation.

**Key.** One function in `paths.py` gives `(platform, role)` for `build-root`, hook and wrapper:

| Part | Source |
|---|---|
| Platform, `xcodebuild` | `platform=` of `-destination` (also with `generic/`), else `-sdk` without its version. `macOS`/`macosx` is `macos`, `iOS`/`iphoneos` is `ios`, `iOS Simulator`/`iphonesimulator` is `ios-simulator`. Other names become a slug |
| Platform, `swift` | `macos` or `linux`, from the host system |
| Role | `derived-data` for `xcodebuild`, `swift-build` for `swift`, or `--role` |
| Delegate worktree | The role is cut to 39 characters and gets `-` and 8 digits of the digest of the checkout path, because parallel builds must not share one folder |

Without a destination or SDK, with several platforms, or with a value that needs expansion, the platform is unknown. The row then gets no key and is never compared. The registered directory of a key is its earliest `active` row that is not evidence, with or without a class. If there is none, it is the folder in the managed root. This choice is only advice for reuse and says nothing about deletion.

Existing free-form roots stay supported as single registered paths. Their parents and siblings are never scanned at settlement.

### 3.4 Readers of the rows

- `communication/state.py` `fingerprint` leaves out `buildRootId` and rows that have `source: "hook"` **and** are `active`. Such a row is a pure observation. Every effective manual change makes the row count, because it removes `source` or ends `active` (3.2). States without the new keys keep their digest.
- `state.project` leaves out rows with `class: "evidence"`, because the stage card tells Workers to reuse what it lists. Legacy rows are listed as before.
- `same_manifest`, `input_digest`, `retirement/preflight.py` `leftovers` and `inquiry/gates.py` stay unchanged. They read the disposition of every row, so settlement refuses a row that contradicts the disk (5.2).

### 3.5 What the cleanup Worker may delete

Nothing in this design grants a right to delete. The cleanup skill already requires that the records of the task show that the task created the path exclusively, that no process uses it and that no lock is held. These checks stay for every row, also in the managed root. `t3-flow.py build-outputs` only adds a filter in front of them, with one verdict per row:

| Verdict | Condition |
|---|---|
| `keep` | Evidence, a protected target, a path with a symlink, a Git worktree or tracked files, or a held lock. Also a path that equals, contains or lies in a row with evidence, a retained row or a row of another task |
| `candidate` | Every other row. The Worker applies the existing checks and may then delete it |

Rows of other tasks come from all repositories that the discovery of the audit finds (section 6), because a state script without the foreign-root rule can have written one, for example during a rollback to step 1. If the discovery does not finish within its limit or a folder cannot be read, every row gets `keep` with the reason `overlap_unknown`. A single damaged state gives a note. The marker proves which task allocated the root. That is enough for scanning it, but it says nothing about later content.

Everything that is not deleted is retained with a reason. The hook gives `class: "cache"` only to a path in the proven managed root. Every other observed path is registered without a class, also if it does not exist yet, because two tasks can see the same missing path before either build starts. The command shows only where it writes and not who owns the content.

## 4. Hook (R2)

### 4.1 Flow

1. A substring test looks for `xcodebuild`, `-derivedDataPath`, `--build-path`, `--scratch-path` and `--output-dir`.
2. The gate decides as today, including the managed-run rule for final-gate commands. A denied command registers nothing.
3. `evaluate_command` exposes per-segment working directories, tokens and context under one internal key. `cmd_check` removes this key, as it does with `context`.
4. **Direct commands** are observed in the hook. **Wrapped commands** (`t3-test-gate.py run`) are not unwrapped there. `cmd_run` observes them itself, after its own decision and after a required lease claim, directly before it starts the process. It uses the arguments and directory that it executes: those of the final specification for a managed run, otherwise the segments of its own evaluation with `--cwd`. A refused run therefore registers nothing. Its warnings go to stderr.
5. `detect.py` maps the flags, in the `--flag value` form and in the `--flag=value` form where the tool accepts it:

| Command | Flag | Kind |
|---|---|---|
| `xcodebuild` | `-derivedDataPath` | `derived-data` |
| `swift build`, `swift test` | `--build-path`, `--scratch-path` | `other` |
| Recognized build and test scripts | The flags above and `--output-dir` | `test-output`, always without `class` |

6. The observer has its own reader (`shell.py`). The gate must find every command that might run, and the observer may use only what certainly reaches a tool in this form. A construct outside the known part of the language, such as a function, `case`, `coproc` or a backtick, makes the whole text unreadable. Then nothing is registered and no root is created. If the text names a path flag, one warning asks to run the build as a command of its own. A shell that is started from the text and reads a startup file first is not certain either: a login shell, every shell but `sh`, `dash` and `bash`, and each one with `BASH_ENV`. After a command that can change what later words mean (`eval`, `source`, `trap`, `alias`, a shell option, a use of `CDPATH`, a command name that is not literal), no later command in this shell or in a shell started from it is certain, also with an absolute path. Relative values resolve against the proven directory. Only `cd DIR &&` with one literal argument moves it, and only for what follows with `&&` and `|`. Every other change of the directory and every keyword ends the proof. A subshell starts with a copy. With an unproven directory, an absolute path is registered only if all places that the gate has found belong to one task. For a path that does not exist yet, the existing prefix is resolved and the rest is normalized. The reader does not predict whether a command is reached: a condition, an earlier failure or `exit` can still prevent it. The row then names a path that does not exist, and settlement accepts that as absent.
7. **No expansion.** The observer cannot know the variables of the shell at the moment a segment runs, so it never expands anything. In shell text, a value is registered only if it is fully literal: the raw segment contains no unquoted `~` at its start or after `=`, no `$` or backtick outside single quotes, and no unquoted glob, brace or history character. Quotes and escapes that only protect literal characters are removed as the shell does. For nested shell text, such as the argument of `sh -c`, the rule applies to every layer: the argument must itself be fully literal in the raw text of the outer layer, before the classifier removes its quotes, and then the same rule judges the inner text. If a layer is not literal, its content is not read, and it gives the warning of step 6 if it names a path flag. Every other value that is not literal registers nothing and gives one warning, which asks for the literal path that `build-root` prints. In the form `run -- <arguments>` and in a managed run, no shell is involved, so every argument is literal.
8. The row gets the class of 3.5 and the key of 3.3. If the state that was already read contains the path, no process starts.

### 4.2 Targets that are never registered

- `/`, the home folder, repository and worktree roots, Git directories, and every ancestor of these
- The global DerivedData folder itself and shared containers such as `/tmp`, `~/Library/Caches` and `~/.t3/scratch`
- Anything inside `~/.claude`, `~/.codex` or `~/.t3/userdata`, and the managed root of another task
- Paths inside a repository that contain tracked files

### 4.3 Bounded write

- Hook and wrapper run `upsert-build-output --if-absent` in the host worktree of the context, also for a delegate. Before that, they check that this worktree resolves to the discovered `stateFile`.
- Inherited `GIT_*` and `T3_WF_*` variables are removed. Then `T3_WF_LOCK_WAIT_MS=500` is set.
- The process has its own process group and a total limit of 2 seconds. All builds of one command share this limit, also for the check for tracked files. When it has passed, later builds are not registered, and a warning says so. The installed hook timeout is 10 seconds. On timeout the group is killed. The atomic rename leaves either the old or the new state.
- Every error is swallowed for the command. The warning may say that registration failed. There is no spool file: the next build tries again, and the settlement scan covers the managed root. `ensure-build-root-id`, folder and marker have the same total limit.

### 4.4 Builds after `completed`

`discover_context` stays unchanged, so the test gate still releases the worktree. A second lookup in `register.output_context`, used only for build outputs, accepts the direct host state when all of these hold:

- the stage is `completed`, and `worktreeRoot` and `taskBranch` match,
- no local `cleanupIntent` exists for this worktree in a group record of this repository, whether open or settled. The same path on a linked machine is another worktree. An intent of an earlier task in this checkout does not count: its `buildOutputCheck.stateId` is not the `buildRootId` of the state, or, without a `stateId`, its `frozenAt` is before `createdAt`. An intent with neither value counts,
- no mark of a started cleanup exists. The intent can be in a dispatching repository anywhere on the disk, so `freeze-cleanup` writes this mark for every worktree on this machine into its Git directory, with `createdAt` and `buildRootId` of its state. The mark counts only for this generation, and in every stage, because a cleanup can also start in `stage3-cr-pr`. It is written under the state lock after the intent is stored and before the command returns, so before the Worker hears of the cleanup. A busy lock is an error, and a repeated `freeze-cleanup` tries again. A worktree without a readable state gets no mark,
- no unfinished confirmed retirement exists in this repository.

It then registers and warns as usual. If one of these records cannot be read, it registers nothing. `cleaned-up` and unmanaged workspaces see no activity.

**A registration that started before a cleanup and ends later** is decided under the state lock:

| It commits | Result |
|---|---|
| Before the mark of the cleanup | A normal row, which the Worker finds. Settlement asks for its disposition. In a confirmed retirement, the changed manifest stops the retirement, as for every other change |
| After the mark or `cleaned-up`, or into a replaced state | The state script refuses it (3.2) |
| Before a settlement is written | The settlement sees the changed registry and must be repeated (5.3) |
| After it | A build that started after the settlement. The audit shows it |

### 4.5 Warnings

At most one combined message per call covers:

- an `xcodebuild` action without `-derivedDataPath`, naming the registered directory of its key. For a known key without one, the hook first creates the managed root within its time limit. If the platform is unknown or this fails, the warning names the `build-root` command instead. Information calls such as `-version`, `-list` and `-showBuildSettings` give no warning,
- a second directory for the same platform and role, naming the registered one (the new path is still registered),
- a value that cannot be registered, or a build into a `cleaned` path.

`format_hook_response` gets an optional `notice`. Without a notice, its output is byte-identical to today. With one, Claude and Codex receive `hookSpecificOutput.additionalContext` without any decision field. Antigravity keeps `{}`, because no message channel is known there. A live probe must confirm each channel before it is enabled. Registration does not depend on it.

## 5. Receipt and settlement (R3)

### 5.1 Receipt

The version stays 1. Three optional fields are added:

- `buildOutputs`: up to 4096 closed objects with required `path` and `disposition` (`deleted`, `already_absent`, `retained`) and optional `reason`, `reclaimedBytes`, `remainingBytes` and `measurement` (`complete` or `partial`).
- `buildOutputsOmitted`: a positive integer, the number of entries that did not fit.
- `correctionAttempt`: a positive integer, only in a correction.

`communication/contracts.py` gains a closed nested `object` type. The contract checks only types and limits. A missing reason or a contradiction is a finding (5.2), so that a report of a finished Worker run can always be stored.

`t3-flow.py build-outputs` prints rows, verdicts (3.5), managed children, sizes and lock probes as a draft of this list. It probes `<root>/.kenotex-runner.lock` without creating it. With `--receipt FILE` it prints the findings for a receipt. The draft always fits: it leaves out evidence and finished absent rows, uses one entry for the managed root if its content needs more than the remaining space, and otherwise lists the first 4096 paths in registry order and sets `buildOutputsOmitted`. The Worker and, for `remote-legacy`, the Dispatcher use this draft, so a first receipt can always be stored.

### 5.2 Findings

A row is **accounted for** by a receipt entry, or by a finished disposition together with a path that is verified to be absent. The same rules apply to old and new receipts.

| Code | Condition |
|---|---|
| `missing_disposition` | A registered cache or unclassified row is not accounted for |
| `row_mismatch` | A row of any class is still `active`, or its path exists and it does not say `retained`. The Worker sets the disposition that matches the disk |
| `still_present` | An entry says `deleted` or `already_absent`, and the path exists |
| `missing_reason` | A `retained` entry has no reason |
| `contradictory_entry` | Two entries for one path, a `retained` entry for an absent path, remaining bytes for a deleted path, or a deleted path that contains a `retained` entry or an evidence row that is not `cleaned` |
| `root_unproven` | The computed managed root exists but is not proven, and has no `retained` entry. It is never scanned |
| `unexplained_directory` | Unexplained content in the proven root reaches 50,000,000 allocated bytes, in one direct child or in several smaller ones together |
| `scan_incomplete` | A path could not be examined within the limit and has no `retained` entry. If the root itself could not be listed, the path is the root |

- What was examined and what is accounted for are independent. The root scan runs for every local receipt, also for an old one, and covers each direct child of the proven root that no row below the root covers. This covers S4 and S6. A receipt entry never removes anything from the scan. A `retained` entry inside a child gets a size of its own, which is left out of the size of the child. The check is `verified` only if every examination was complete.
- A finding in the root is accounted for by a `retained` entry for the root or the child, or by a registered row for one of them. A path outside the root, registered or not, accounts for nothing in it. A registered path explains its own tree only, so the rest of its parent is measured without it. A `retained` entry for the root also covers the registered rows in it, which must then say `retained`.
- A path exists if an entry is on the disk at that place, also a link that leads nowhere. Evidence behind such a link counts as removed.
- Evidence never needs deletion or a receipt entry. If evidence is gone, the Worker sets its row to `cleaned`, and the check is `unverified` with the reason `evidence_removed`, so the user learns about it.
- A busy or locked cache is accepted as `retained` with its reason.
- Entries for paths that are neither registered nor in the proven root are not read. They are listed as unverified.
- A `retained` entry with a reason resolves every finding except `contradictory_entry` and `row_mismatch`, which the Worker resolves in its receipt and in the row. A correction can therefore always succeed without a deletion.

### 5.3 Which step checks what

| Step | Check |
|---|---|
| `cleanup-receipt` | Shape, binding and attempt, as today. For a locally checkable task the answer also lists the findings, computed before any lock. **Findings never prevent the write or the wake.** The Worker corrects its receipt in the same run by writing it again, which is allowed until the settlement starts |
| First `settle-cleanup` with a completed run | Full reconciliation before the group lock. Then it takes the state lock of the worktree and the group lock. Under both, all existing checks run, and receipt digest, run, attempt and registry digest are compared with those of the reconciliation. Then either `organizePending` and `buildOutputCheck` or a correction (5.4) is written |
| Repeated call with `organizePending`, `--confirm-organized`, or an already settled task | No scan. Behavior as today |

- The registry digest covers `ownership.buildOutputs`, `buildRootId`, `createdAt` and the marker. The state file is read again under both locks. A difference returns `action: "retry_settle"` and writes nothing.
- **Order of the locks:** first the lock file of the state script, for at most 2 seconds, then the group lock with its usual limit, then the receipt lock. The state lock is released after the group record is written. Every write of the state is therefore either seen by the comparison or happens after the settlement. If a lock is busy, the answer is `retry_settle`. Existing code that holds a group or task lock and calls the state script cannot cause a deadlock, because `settle-cleanup` gives up after its limit. Nothing is measured while the locks are held.
- The scan runs in a child process with its own process group (`scan.py`). It sends one line per finished item. After 10 seconds the parent stops reading, kills the group without waiting for it, and treats everything without a result as unfinished. A blocked system call therefore cannot hold the command.
- **Too many outputs.** The settlement itself counts the entries that a complete receipt needs at least: one for each registered path outside the managed root that is not evidence and is not verified to be absent (a path without a result counts), and one for the managed root if it needs any, also if the receipt already has it. Only if this number is above 4096, and every finding left is `missing_disposition` or `scan_incomplete` for a registered path outside the managed root whose row says `retained`, does the task settle as `unverified` with the reason `too_many_outputs`, the count and the number of unfinished measurements. Every other finding, above all `row_mismatch` and everything about the managed root, still opens a correction. No row can stay `active` in this way, and nothing that could be reported is skipped. The draft uses the same count. If not everything fits, required entries come before paths that are already gone, and the root gets an entry only if it needs one or there is room.

`buildOutputCheck` holds `status` (`verified`, `unverified`, `skipped`), reason, receipt digest, time and `stateId`, the `buildRootId` of the state that was compared under the state lock. The last one is missing if that state has no ID or could not be read. Unverified entries, an explained but unproven root and every examination that was not complete give `unverified`, also if an entry accounts for the path. The answer of `settle-cleanup` repeats it, and the Dispatcher includes every status other than `verified` in the settlement milestone.

### 5.4 Correction

The intent has the number of the current attempt, `correctionAttempt`. It is 0 if the key is missing.

**Opening.** A first settlement with findings writes the following in one transaction and returns `action: "correct_receipt"`:

- the refused run with its attempt and its receipt digest (or null) goes to `cleanupIntent.cleanupRunHistory[]`,
- `cleanupRunId` becomes null, so the existing code for an unbound cleanup applies again,
- `correctionAttempt` increases by one,
- `correction` holds a request ID, the marker `[t3-cleanup:<group>:<command>:fix-<n>]`, the findings and a frozen message.

**The refused receipt leaves first.** While `settle-cleanup` holds the group lock and before it commits the new attempt, it takes the receipt lock and renames `cleanup-<group>-<command>.json` to `refused-cleanup-<group>-<command>-<attempt>.json`. The lock order stays. All readers select receipts by the prefix `cleanup-` (`communication/drift.py`, `transport.py`, `continuation.py`, `groups.py`, `policy/stop_debt.py`, `retirement/facts.py`). For each of them the state is the same as before the first receipt: no wake to repeat, no discharged debt and no proof. They need no change.

The correction state follows from four facts, and `cleanup_correction.py` has the only function that derives it, for `settle-cleanup`, `cleanup-receipt` and retirement:

| Attempt n in the group record | Active receipt | Refused file of attempt n | State |
|---|---|---|---|
| any | yes | no | Reported, waits for the settlement |
| any | no | no | Waits for a receipt, or for the bind |
| any | no | yes | **Refusal in progress.** The process ended, or another process is between rename and commit |
| any | yes | yes | Impossible, because `cleanup-receipt` refuses every write for an attempt with a refused file and holds the group lock in shared mode while it checks |

In a refusal in progress, the next `settle-cleanup` restores the active name under its locks and starts again from the reconciliation. The refused bytes never change. An error in the transaction restores the name at once. Retirement waits in this state.

If the refused run left no receipt, there is nothing to rename. Its history row then has `receiptDigest: null`, and everything else is the same.

`communication/transport.py` `deliver_worker_wake` gets one new rule: for the kind `cleanup`, a missing active receipt gives the status `superseded` without a host call. Today it rebuilds the wake from the arguments of its caller. If the active receipt is a newer one, the existing code already uses its digest. It checks again after the transport probe, and after a failed send before it returns the arguments for a manual one. A process that is paused after such a check can still send one old wake. The Dispatcher then repeats `settle-cleanup` and gets the same correction, so this has no effect.

The message carries the existing bind header, path, code and size of each finding, the allowed next steps, the attempt number, the schema of the list and the absolute path of the current `t3-flow.py`. A Worker with an older skill text can follow it.

| Call while attempt n is current | Result |
|---|---|
| `settle-cleanup` with the last refused run, nothing bound | The same correction again |
| `bind-cleanup` with a new run | Bound. The search in messages uses the marker of the correction |
| `bind-cleanup` or a receipt with a run from the history | Refused |
| `cleanup-receipt` with an attempt other than n | Refused, before the shortcut for identical content. This also keeps a late receipt of the refused run out |
| `cleanup-receipt` of a Worker or Dispatcher with attempt n while a refused file of attempt n exists | Refused with the request to repeat `settle-cleanup` |
| `cleanup-receipt` with attempt n before the bind | Accepted, as for a first cleanup today |
| `settle-cleanup` with the bound run, completed, receipt n without findings | Settlement as today |
| The same with findings or without a receipt n, or the run ended as failed, cancelled or interrupted | Attempt n+1 |

**A correction receipt reports only its own run and the current state.** It does not repeat earlier removals, so it cannot outgrow its limits. A path that the first run deleted needs no entry, because its row says `cleaned` and the disk confirms it (5.2). The refused files keep the earlier reports. `retirement/phases.py` `summary_facts` is the only reader that needs them: it joins `removedWorktrees` and `deletedBranches` of the refused receipts and the settled one without duplicates. The answer of a settled `settle-cleanup` lists the refused files, so the Dispatcher can report them too.

For `remote-legacy`, only the Dispatcher writes receipts, also in a correction.

**Limit.** After the third correction, `settle-cleanup` returns `action: "correction_exhausted"` with the findings, opens nothing and stores `exhausted: true` in `correction`. A repeated call checks again and settles if the problem is gone. The Dispatcher reports this to the Main Window. `settle-cleanup --extend-correction --evidence REF` opens one more attempt after the decision of the user and removes the flag. A settlement also removes it.

A first cleanup run that ends without any receipt gives the same error as today. This change does not add a new way to reach that state.

### 5.5 Readers of the run

- `sidebar/archive.py`, `sidebar/tidy.py` and `inquiry/gates.py` compare with the bound run. After rebinding this is the correction run, so they need tests but no new rule. While a correction is unbound, the task is unsettled and they refuse, as before the first bind.
- `retirement/execute.py` `_cleaned` returns the runs of `cleanupRunHistory` with the bound run, so that `retirement/plan.py` counts them.
- `retirement/phases.py`: during a correction the Dispatcher always has the next action, also after a run without a receipt. `progress` therefore skips the halt `cleanup_receipt_missing` if `correctionAttempt` is above 0 or if the state is a refusal in progress. The observations collected before may come from different moments. Before `progress` returns this halt, it therefore reads the intent and both receipt names once more under the shared group lock, which excludes the rename and its reversal. Validity is decided as today by `receipt_of` in `retirement/facts.py`: a file that is unreadable, invalid or bound to another task counts as no receipt. It halts if this one reading still shows the same bound run, attempt 0, no refused receipt and no valid active receipt. A busy lock, a refused receipt or a changed intent is a wait. A valid receipt continues with the existing rules, from new observations. During a correction it returns the existing waits `cleanup_running`, `dispatcher_working` or `dispatcher_stalled`, and the detail text names the correction. The stored `exhausted` gives the existing halt `cleanup_failed`.

### 5.6 Special cases

| Case | Behavior |
|---|---|
| `remote-legacy` with a declared target on this machine | Resolve the verified frozen target and check it like a local task |
| `remote-legacy` with a linked environment, or without a declared target | `skipped: remote`. The existing rule for a verified Dispatcher receipt stays |
| Worktree missing | `skipped: worktree_missing` |
| Worktree present, no workflow state | `skipped: state_missing`. A leftover root is visible in the audit |
| Damaged state | Settles as `unverified: state_damaged`, because `reset` also refuses a damaged state and the task could not recover otherwise |
| Coordinator retirement, grouped | The same gate. The correction is **report-only** |
| Coordinator retirement, direct | `retirement/direct.py` accepts one optional `buildOutputs` key. No host scan |

**Report-only correction.** If the frozen command has an `inputDigest`, the correction message says that this run deletes nothing, does not repeat `check-inputs` and adds or reopens no row. It may set the disposition of existing rows and write the receipt, with large unregistered content as `retained`. The original digest covers dispositions that the first run has changed legitimately, so repeating the comparison would always fail. Nothing is lost: the check protects deletions, and the retirement still compares HEAD, manifest, children and runs with the confirmed plan before its next step. The rule is documented in `skills/t3-task-cleanup/SKILL.md` and `references/coordinator-cleanup.md`.

## 6. Disk audit (R4)

`t3-flow.py disk-audit [--json]` gets its own early branch in `main`, before group, snapshot and fenced-flow handling. It works outside a repository.

**Discovery** runs in the same supervised child as the measuring: worktree pointers in `~/.t3/worktrees/*/*`, the current repository and the markers in `~/.t3/scratch/build/v1`. State, group and flow files are opened read-only, without locks and without following symlinks. Git is not started. If the common Git directory is not named `.git`, the primary checkout is the `worktreeRoot` of its state, provided that the Git pointer there leads back to this directory. Otherwise the audit is incomplete.

**Categories**

| Category | Content |
|---|---|
| `awaiting_qa` | Tasks with the stage `completed` or a delivered flow, without a cleanup, and tasks with an unfinished cleanup |
| `settled_worktree` | Settled tasks whose host worktree still exists |
| `unproven_settlement` | Worktrees that look finished, without a proof |
| `active_output`, `retained_output`, `orphan_output` | Registered outputs and unexplained content of managed roots |
| `external` | The folders below |

**Which category a worktree gets.** An intent is considered only if its environment is this machine and its `expectedWorktree` is this worktree. A **settled** intent belongs to the current state only if its `buildOutputCheck.stateId` equals the `buildRootId` of that state. If one of them is missing, for example in a state from an older version or from the code of step 1, nothing is proven. Time values are never compared. An intent that is **not settled** needs no generation, because it only shows that a cleanup at this path is unfinished. The first matching line decides:

| Current state | Intent | Result |
|---|---|---|
| Any readable state | Not settled, also during a correction or while the organize step waits | `awaiting_qa` with `cleanup: "unfinished"` |
| Stage `completed`, or another stage before `cleaned-up` with a delivered flow | No unsettled one | `awaiting_qa` |
| Another stage before `cleaned-up` | No unsettled one | Running work, no row for the worktree |
| `cleaned-up` | Settled, and it belongs to the state | `settled_worktree` |
| `cleaned-up` | None of these | `unproven_settlement` |
| Missing or damaged | Any | `awaiting_qa` if one is not settled, else `unproven_settlement` |
| Missing or damaged | None | No row, only a note |

`unproven_settlement` has `settlement: "unknown"`. It can be a standalone or directly retired task, a task that was settled before this change, or the target of a task whose group belongs to a repository that the audit did not find, because no registry of repositories exists. A settled intent that does not decide the row is named in a note. Running work appears only through its outputs.

| External folder | Below |
|---|---|
| `Library/Developer/Xcode/DerivedData`, `Library/Developer/CoreSimulator/Devices`, `.t3/userdata`, `.claude`, `.codex` | Home |
| `Library/Developer/CoreSimulator/Images`, `Cryptex`, `Profiles/Runtimes` | System root |

`external` is advisory and has its own total. Its rows also have `entryCount` (direct children), `oldestModifiedAt` and `newestModifiedAt`. `--system-root PATH` replaces `/`. Every test sets it with a temporary `HOME`, so no test reads a folder of the host.

**Measuring:** `lstat` only, `st_blocks * 512`, no symlinks, no other mounts, each `(st_dev, st_ino)` counted once. Specific outputs are measured before the worktree or folder that contains them. Each byte belongs to one row, and overlaps are listed.

**Limits:** 10 seconds in total, enforced by the parent process as in 5.3, 2 seconds and 250,000 entries per root. A share of the time is reserved for each category, so one external folder cannot use all of it. Unfinished sizes are lower bounds and are marked. These values are starting points and need measurement.

```json
{
  "version": 1,
  "complete": false,
  "limits": {"totalSeconds": 10, "perRootSeconds": 2, "maxEntries": 250000},
  "totals": {"allocatedBytes": 8192, "externalBytes": 0, "partial": true},
  "rows": [
    {"category": "retained_output", "repository": "repository-key", "task": "task-key",
     "path": "/absolute/path", "allocatedBytes": 8192, "complete": true, "notes": []},
    {"category": "unproven_settlement", "repository": "repository-key", "task": "task-key",
     "path": "/absolute/worktree", "allocatedBytes": 0, "complete": false,
     "settlement": "unknown", "notes": ["No group cleanup is known for this worktree"]},
    {"category": "external", "repository": null, "task": null,
     "path": "/absolute/DerivedData", "allocatedBytes": 0, "complete": false, "entryCount": 12,
     "oldestModifiedAt": "2026-01-01T00:00:00Z", "newestModifiedAt": "2026-02-01T00:00:00Z", "notes": []}
  ],
  "overlaps": [],
  "notes": ["An external root exceeded its limit"]
}
```

Text and JSON are rendered from the same result. Damaged, foreign and unreadable items give a note for that item only. If such an item can hold rows that are now missing, the totals are partial. Discovery reports this next to its notes, so a note that is only information does not change it.

## 7. Changes to existing files

| File | Change |
|---|---|
| `references/workflow-state.schema.json`, `scripts/t3-workflow-state.sh` | Section 3 |
| `communication/state.py` | Fingerprint and stage-card rules |
| `communication/contracts.py`, `references/group-cleanup-receipt.schema.json` | Section 5.1 |
| `communication/group_receipts.py` | Calls to `reconcile` and `cleanup_correction.py`. Logic stays in the new files |
| `communication/group_cli.py` | Findings and correction in the output, `--extend-correction` |
| `policy/test_gate.py`, `scripts/t3-test-gate.py` | Per-segment data, `notice`, registration in the hook and in `cmd_run` |
| `communication/transport.py` | No cleanup wake without an active receipt |
| `retirement/execute.py`, `phases.py`, `direct.py` | Run history, progress and summary, optional key |
| `scripts/t3-flow.py` | `build-root`, `build-outputs`, `disk-audit`, each as a thin call |
| `scripts/install-skills.sh`, `tests/test_install.py` | Package list and glob |

**Documentation:** `skills/t3-task-cleanup/SKILL.md`, `skills/t3-branch-dispatcher/SKILL.md`, `references/coordinator-templates.md`, `references/communication.md`, `references/coordinator-cleanup.md`, both plugin READMEs, both root READMEs and `docs/agent-architecture.md`. English and Chinese versions change together.

`kerrigan/` is not touched. Edits in the installer, `group_cli.py`, `test_install.py` and the READMEs stay small, because a parallel branch also changes them.

## 8. Compatibility and rollback

- No bulk migration. Three-field rows and calls stay valid. Two behaviors change on purpose: finished rows need `--reopen`, and different spellings of one path merge.
- Code from before step 1 of section 9 refuses rows and receipts with new keys. It fails closed and loses no data.
- **The supported rollback target is step 1 or later.** Step 1 only reads the new keys and writes none. From there, every stored state and receipt stays readable, and receipts keep their bytes and digest. A return to an older version is not supported once a new key was written, because settled receipts are proof for retirement and must not be rewritten.
- **Hook only:** revert the registration. Rows stay valid. This is the most likely rollback.
- **Settlement check only:** revert the calls to `reconcile`. Finish open corrections first.
- **Audit only:** remove the subcommand. It stores nothing.
- No rollback step deletes build output.

## 9. Implementation sequence

Each step is one commit with green suites.

1. **Readers:** row and state validator, both schemas, nested objects, optional receipt fields. Nothing writes the new keys yet.
2. **Identity and upsert:** `paths.py`, `buildRootId`, marker, merge rules, lock deadline, `build-root`, fingerprint and stage-card rules. The fingerprint change must precede any hook write.
3. **Measure and reconcile:** `scan.py`, `reconcile.py`, `build-outputs`.
4. **Settlement:** findings in both commands, correction with the rename of refused receipts, run history, local cross-repository targets. This step has the highest risk and gets its own review.
5. **Hook and wrapper:** probe sandbox access and warning channels, then detection, registration, the lookup after `completed`, and warnings.
6. **Audit:** the unchanged-tree test first, then the command.
7. **Documentation, installer and full regression.**

## 10. Tests and acceptance criteria

All tests use a temporary `HOME`, a temporary system root and temporary repositories. Size fixtures contain really allocated blocks, not sparse files.

| Criterion | Design | Main tests |
|---|---|---|
| AC1 | 3.1, 3.2 | Old and new rows, invalid values, merge, path aliases, preserved finished rows, reopen, refused evidence-to-cache, no-op without a write |
| AC2 | 4.1, 4.3 | Three payload formats from host and delegate, both flag forms, `cd`, relative and missing paths, protected targets |
| AC3 | 4.5 | Missing flag, second directory, information calls, no decision field, equal decisions with and without registration |
| AC4 | 4.3 | Locked, damaged, read-only and slow state, inherited `T3_WF_LOCK_HELD`, time limit |
| AC5 | 5.2, 5.3 | S4: below, at and above the threshold, large sibling beside a registered path |
| AC6 | 5.2 | S6: empty registry, with old and new receipt |
| AC7 | 3.5, 5.2, I-1 | Evidence, held lock and busy process retained with a reason, unchanged tree after settlement |
| AC8 | 5.3, 8 | Old receipts, pending and finished settlements, replays |
| AC9 | 6 | All categories in two repositories, `cleaned-up` without an intent, with a correction, with `organizePending` and settled, a cross-repository target whose source repository is not found, each line of the category table, a new state at the path of a settled task with the same `createdAt`, in the same and in a recreated worktree, a replacement written by the code of step 1, a settled intent without an ID, a linked task with the same path, hard links, nested outputs, symlinks, snapshot of names, bytes, modes, modification times and lock files |
| AC10 | 6 | Tree over the limit, minimal time limit, a blocked file operation (named pipe or stub), marked partial result |
| AC11 | 7 | All suites in the root `CLAUDE.md`, installer check and removal |

Additional regression cases:

- **Plan guard:** a hook row does not void an approval. A manual row, and a manual promotion, completion or reopening of a hook row, does.
- **After `completed`:** registration and the `build-root` command named in the warning work, the test gate stays released, and no row is added once a cleanup intent or a confirmed retirement exists.
- **Lifecycle:** a registration paused before its commit, continued after `cleaned-up` and after `init --force`. A registry changed during the reconciliation gives `retry_settle` without `organizePending`. A manual upsert, `init --force` and `reset` that start after the last comparison finish only after the settlement is written.
- **Generation:** `init --force` and `reset` with a fixed clock never reach the earlier root. An ID in the input of `init` is replaced. The settlement writes `stateId`, and a state without an ID settles without it.
- **Managed root:** `HOME` behind a symlink, a 48-character role in a delegate, a missing and a foreign marker, `--renew`.
- **Key:** macOS, iOS and simulator destinations, missing, several and variable destinations, two existing free-form folders for one platform (the second warning names the first, and both rows stay without a class), builds from host and delegate.
- **Expansion:** through the hook and `run --command`: `$HOME` unquoted and in double quotes, also after `unset HOME`, `~/` after a space and after `=`, globs and braces (no row, one warning, same gate decision and execution), `sh -c "… '$HOME/build'"`, where the outer shell expands the value (the same result), a fully literal `sh -c '…'` (one row), and literal values with spaces, quotes, escapes and a single-quoted `$` (one row). A fixture command writes down the path that it receives, and the test compares it with the row.
- **Wrapper:** both forms with `--cwd` in another managed checkout and a relative output, a command refused by scope, a refused lease.
- **Deletion verdict:** an existing shared free-form folder, two repositories that observe the same missing folder, a new row from another repository inside a managed cache (refused), the same row written by the code of step 1 (the cache gets `keep` after the return to the new version), adding, finishing and reopening rows after `--renew` with a settlement at the end, evidence inside a registered cache, a path that another task has registered.
- **Correction:** each row of both tables in 5.4, duplicate send, lost reply, an end between rename and commit followed by retirement `next`, by a repeated receipt of Worker and Dispatcher and by `settle-cleanup`, retirement paused between a missing active receipt and its halt while `settle-cleanup` restores the receipt (continues), a malformed or foreign active receipt after the end of the run (halts as today), a correction run without a receipt, an exhausted correction seen by retirement, a refused receipt with an unacknowledged wake (drift, wake delivery and Stop guard ignore it), a delivery that was paused after the write and continues after the refusal, changed files without a new receipt, the limit and its extension.
- **Local `remote-legacy`:** Dispatcher receipt with an unexplained 50 MB folder, correction, corrected Dispatcher receipt, settlement. A linked target is skipped.
- **Grouped retirement:** the first run changes a disposition and removes a child, the report-only correction retains a large folder, and the same confirmation continues. The final summary names the removed child and branch exactly once. A changed HEAD or an additional row still stops it.
- **Readers after settlement:** archive, tidy, inquiry and retirement accept the corrected task and see no `active` row. A cleaned path that was built again settles only after its row says `retained`, and the preflight then reports no leftover.
- **Registry size:** 257 retained caches settle. 4097 active caches with an empty or a bounded receipt give a correction. After their rows say `retained`, they settle as `unverified`, for receipts of a Worker and of a Dispatcher, also if the scan returns no result for any path. 5000 unexplained folders in the managed root settle with one entry for the root. A refused receipt with 4096 deleted entries is followed by a correction with one retained entry, which settles.
- **Rollback:** the code of step 1 reads a settled receipt with all new fields.

**Existing fixtures:** the settlement fixture in `tests/test_groups.py` names a worktree that does not exist, so it takes the skipped path. The registered paths in the retirement fixtures belong to the direct or archived lane, which does not use the settlement gate. `init` output gets one more key, and a search found no existing test that compares the complete output. No fixture is expected to change. Any that does needs a named reason in the commit.

## 11. Answers to the open questions

1. **Location and proof:** section 3.3. Free-form roots count as single paths only.
2. **State lock:** bounded wait of 500 ms, total limit of 2 seconds, no spool, next build and settlement scan as fallback.
3. **Split of the check:** `cleanup-receipt` reports findings and the first `settle-cleanup` enforces them. Confirmation checks nothing again.
4. **Capable Worker:** the distinction is not needed. The same rules apply to every receipt, and the correction message contains everything that an older Worker needs.
5. **Builds after `completed`:** registered through the separate lookup, with the exclusions in section 4.4.

## 12. Remaining risks

| Risk | Handling |
|---|---|
| A sandboxed harness may not write to `~/.t3/scratch` | Probe before the managed root becomes the default advice. Free-form registered paths stay supported |
| Warning visibility differs between harnesses | Live probe, registration is independent of it |
| Flags hidden in scripts or variables are not seen | The managed root is the fallback. The documentation states the limit |
| A state reset replaces `buildRootId` | The old root is no longer scanned at settlement and appears as an orphan in the audit |
| Files change between scan and confirmation | Accepted. The check describes one point in time, and the audit shows later growth |
| A blocked system call can keep the killed child alive in the system | The command returns in time without it. The child holds no lock |
| Many Workers with an older skill text need a correction run at first | The message is self-contained. The skill is updated in the same release |
| APFS clones share blocks | Sizes can overstate the space that deletion frees. The output says so |
