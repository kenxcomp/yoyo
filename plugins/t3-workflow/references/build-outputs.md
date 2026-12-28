# Build outputs: registration, cleanup check and disk audit

A task records where its builds write in `ownership.buildOutputs[]`. The test hook fills this list. The cleanup receipt reports what happened to each output, and `settle-cleanup` compares both with the disk. `disk-audit` shows what is left over on this machine.

- Nothing here deletes a build output. Only the cleanup Worker deletes, after the checks of `t3-task-cleanup`.
- Registration and warnings never change a command, its exit code or the decision of the test gate.
- A name or an observed command is never proof of ownership.

`FLOW` is `python3 -B <plugin-root>/scripts/t3-flow.py`, and `STATE` is `bash <plugin-root>/scripts/t3-workflow-state.sh`. Run both in the worktree of the task. Every `FLOW` command prints one JSON value or, where stated, plain text. An error is a line on stderr that starts with `t3-flow:` and a nonzero exit code.

## 1. Rows

| Key | Values |
|---|---|
| `path` | Absolute path |
| `kind` | `derived-data`, `test-output`, `other` |
| `disposition` | `active`, `cleaned`, `retained` |
| `class` (optional) | `cache` can be rebuilt, `evidence` must be kept |
| `platform`, `role` (optional, together) | `[a-z0-9][a-z0-9-]{0,47}` |
| `source` (optional) | `hook`, never set by hand |

`STATE upsert-build-output (--file F | --json J) [--reopen]` adds or merges one row. Rows match by resolved path, omitted optional keys keep their value, and the stored spelling of the path stays. An older state can hold several spellings of one path. The call then changes all of them. The last lines of the output are:

```text
BUILD_OUTPUT_COUNT=<number of rows>
BUILD_OUTPUT_RESULT=added|updated|unchanged|preserved|reopened
```

- `active` on a finished row changes nothing and gives `preserved`. Only `--reopen` makes it active again.
- `evidence` to `cache`, a given `source`, a new row in a foreign managed root, and an unknown key exit with 2 and change nothing.
- An unchanged row is not written, so the state file keeps its bytes.
- `--if-absent --expect-created-at TIME --expect-build-root-id ID|none` is the form that the hook uses. It only adds. An existing row gives `unchanged`. The two `--expect-*` options also work without `--if-absent`. The stage `cleaned-up`, a started cleanup or another state than expected exits with 2.
- `T3_WF_LOCK_WAIT_MS=N` limits the wait for the state lock. After that, the script exits with 75.

`STATE ensure-build-root-id --expect-created-at TIME --expect-build-root-id ID|none` prints `BUILD_ROOT_ID=<32 hexadecimal digits>`. `init` writes a new random `buildRootId` into every new state. `patch` refuses the key.

## 2. Managed build root

```text
~/.t3/scratch/build/v1/<repository>/<buildRootId>/
    .t3-build-root.json
    <platform>__<role>/
```

`FLOW build-root --platform P --role R [--kind K] [--class C] [--renew]` prints one absolute path as plain text, creates its folder and registers it. Defaults are `derived-data` and `cache`. Repeated calls print the same path. In a delegate worktree, the role gets a suffix, and the row goes to the state of the host worktree. It refuses a cache in a folder that is, contains or lies in registered evidence, and names another role. It also refuses a folder that a symlink leads out of the root. For a `cleaned` or `retained` folder it creates nothing and names `--reopen`. It refuses a root without a valid marker that has content, and names `--renew`. `--renew` starts a new root and keeps the old one as a row without a class.

## 3. Hook

The hook and `t3-test-gate.py run` watch allowed commands in a managed worktree:

| Command | Flag | `kind` |
|---|---|---|
| `xcodebuild` | `-derivedDataPath` | `derived-data` |
| `swift build`, `swift test` | `--build-path`, `--scratch-path` | `other` |
| Build and test scripts | The flags above and `--output-dir` | `test-output` |

- Only a path that is written literally is registered. `$HOME`, `~`, globs and command substitution are never expanded.
- A relative path is registered only if the text of the command proves its directory. Only `cd DIR && …` with a literal path moves it. After any other `cd`, a keyword such as `if` or `for`, or an option such as `-C`, write the absolute path.
- Nothing is registered if the text has a function definition, `case`, backticks or another form that the observer does not know, and nothing after `source`, `eval`, `trap`, `alias`, a shell option or a use of `CDPATH`. The same holds for the text of a login shell, of `zsh -c` and of a shell with `BASH_ENV`, because a startup file runs first. If such a text names an output folder, a warning asks you to run the build as a command of its own.
- A row shows where a command writes if it runs. An earlier failure or `exit` can still prevent that.
- Folders such as `/`, the home folder, a repository, `/tmp` and the global DerivedData folder are never registered.
- Only a path in the managed root of the task gets `class: "cache"`.

After the stage `completed`, registration goes on until a cleanup of this worktree or a confirmed retirement starts. `freeze-cleanup` records the start in `t3-build-cleanup.json` in the Git directory of the worktree, also for a cross-repo task on the same machine. The state script then refuses every registration by hook or `build-root`, in every stage. `build-root` then also stops for a folder that is already registered. If it reports a busy `workflow_state` lock, repeat it. A cleanup of the same path on a linked machine, or of an earlier task in the same worktree, has no effect here.

A warning starts with `[T3_BUILD_OUTPUT]`. Claude and Codex get it as `hookSpecificOutput.additionalContext` with `hookEventName: "PreToolUse"` and without a decision. `run` prints it to stderr. There is at most one message per command. It appears for an `xcodebuild` action without `-derivedDataPath` and names the folder to use, for a second folder with the same platform and role and names the registered one, for a path that is not literal, for a command that cannot be read with certainty, and for a build into a `cleaned` path.

## 4. Cleanup receipt

Three optional fields:

- `buildOutputs`: at most 4096 objects with `path` and `disposition` (`deleted`, `already_absent`, `retained`), and optional `reason`, `reclaimedBytes`, `remainingBytes`, `measurement` (`complete`, `partial`).
- `buildOutputsOmitted`: the number of entries that did not fit.
- `correctionAttempt`: the number of the correction, only in a correction.

`FLOW build-outputs [--receipt FILE]` prints:

```json
{"version": 1,
 "rows": [{"path": "/…", "kind": "other", "disposition": "active", "exists": true,
           "verdict": "keep", "reason": "retained", "allocatedBytes": 8192, "complete": true, "locked": false}],
 "root": {"path": "/…", "status": "proven", "children": [{"path": "/…", "allocatedBytes": 8192, "complete": true, "explained": false}]},
 "draft": {"buildOutputs": [{"path": "/…", "disposition": "retained"}]},
 "findings": [], "notes": []}
```

`rows` also have the optional keys of section 1. `root.status` is `proven`, `unproven`, `absent` or `none` (no ID). `verdict` is `keep` or `candidate`. A candidate is not permission to delete. `draft` holds the fields for the receipt. Add a `reason` to each `retained` entry. `findings` is empty without `--receipt`.

A finding is `{"code", "path", "allocatedBytes", "complete", "next"}`. `allocatedBytes` can be null, and `next` is a list of possible steps.

| Code | Meaning |
|---|---|
| `missing_disposition` | A registered cache or unclassified output is not in the receipt |
| `row_mismatch` | The row is still `active`, or the path exists and the row does not say `retained` |
| `still_present` | The receipt says that the path is gone, but it exists |
| `missing_reason` | A `retained` entry has no reason |
| `contradictory_entry` | Entries contradict each other or the disk |
| `root_unproven` | The managed root has no valid marker and no `retained` entry |
| `unexplained_directory` | Unexplained content of the managed root reaches 50,000,000 bytes |
| `scan_incomplete` | A path could not be examined in time and has no `retained` entry |

## 5. Settlement

`FLOW group cleanup-receipt` always stores a well-formed receipt. Its answer has `findings`, a list that is empty if nothing is wrong or if nothing can be checked here. The first `FLOW group settle-cleanup` for a completed run gives one of these `action` values, with exit code 0:

| `action` | Further fields | Next step of the Dispatcher |
|---|---|---|
| `organize_once` | `buildOutputCheck` and the existing fields | As before |
| `correct_receipt` | `correctionAttempt`, `correlationMarker`, `clientRequestId`, `authorizedMessage`, `workerThreadId`, `findings` | Send `authorizedMessage` once to the Worker, then `bind-cleanup` with the new run |
| `retry_settle` | `reason` | Repeat the same call |
| `correction_exhausted` | `findings` | Report to the Main Window |

- `buildOutputCheck` is `{"status", "reason", "receiptDigest", "checkedAt", "stateId"}`. `status` is `verified`, `unverified` or `skipped`. `reason` is null or one of `too_many_outputs`, `evidence_removed`, `state_damaged`, `root_unproven`, `unfinished`, `unverified_entries` for `unverified`, and `remote`, `worktree_missing`, `state_missing` for `skipped`. `stateId` is missing without an ID. The answer `settled` repeats it and lists `refusedReceipts` as paths.
- The marker of correction n is `[t3-cleanup:<group>:<command>:fix-<n>]`. The refused receipt is moved to `refused-cleanup-<group>-<command>-<n-1>.json` beside the active one.
- The receipt of a correction carries `correctionAttempt: n` and only what this run did and what is there now.
- After three corrections, `settle-cleanup … --extend-correction --evidence REF` opens one more after the user has decided.
- While a correction waits for its receipt, `FLOW group wake --kind cleanup` prints `null`, because nobody may act on the refused one.
- A finished settlement and a repeated call with a pending organize step are not checked again.

## 6. Disk audit

`FLOW disk-audit [--json] [--system-root PATH]` works in any folder and changes nothing: no file, no lock, no Git command. Without `--json` it prints a table.

```json
{"version": 1, "complete": true,
 "limits": {"totalSeconds": 10, "perRootSeconds": 2, "maxEntries": 250000},
 "totals": {"allocatedBytes": 8192, "externalBytes": 0, "partial": false},
 "rows": [{"category": "retained_output", "repository": "…", "task": "…", "path": "/…",
           "allocatedBytes": 8192, "complete": true, "notes": []}],
 "overlaps": [], "notes": []}
```

| `category` | Content |
|---|---|
| `awaiting_qa` | Worktrees of finished tasks without a finished cleanup. `cleanup: "unfinished"` if one has started |
| `settled_worktree` | Worktrees whose cleanup is settled |
| `unproven_settlement` | Worktrees that look finished without a proof, with `settlement: "unknown"` |
| `active_output`, `retained_output`, `orphan_output` | Registered outputs and unexplained content of managed roots |
| `external` | Large folders of other tools, for information only, with `entryCount`, `oldestModifiedAt`, `newestModifiedAt` |

`complete` is `false`, and `totals.partial` is `true`, if a size is a lower bound or if a record, folder or build root could not be read, so that rows can be missing. `notes` names each of them. Other notes are only information, for example about a worktree without a workflow state.

Sizes are allocated blocks. A row with `complete: false` is a lower bound. Files that share blocks (APFS clones) are counted fully, so deleting them can free less.

## 7. Return to an older version

`init` writes `buildRootId` into every new state. A version of the plugin without this feature refuses a state or receipt that has one of the new keys. It loses no data, but every command for such a task stops with an error. So a return to such a version is not supported while a task, or a settled receipt that a retirement still needs, has these keys. To stop only the registration, remove the two calls of `_record_builds` in `scripts/t3-test-gate.py`. States and receipts then stay valid.
