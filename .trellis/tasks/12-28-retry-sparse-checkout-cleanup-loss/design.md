# Preserve sparse-checkout edits through retry capture, adoption and cleanup

Use one private-index capture policy for explicit snapshots, automatic session planning, candidate diffs, result pinning, pre-adopt backups and pending-adoption recovery. Capture tracked changes and non-ignored additions outside the sparse rules. Refuse an incomplete capture and an adoption deletion that the checkout cannot represent. The store must have evidence of preservation before it removes a candidate.

`prd.md` governs scope and carries the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Production changes stay in `retry/snapshots.py` and `retry/store.py`, use the standard library, and keep the CLI, panel, native bridge and stored formats compatible.

The capture and apply mechanisms below were prototyped on Git 2.54.0 in scratch repositories (cone, non-cone and sparse index). The prototype is evidence for the choice of mechanism. The Red-to-Green tests remain the proof.

## Amendment after the rebase onto 07fe587

PR #54 (Native UI Bridge) landed first. Its contract says that a saved `-post` ref is never moved and that deferred cleanup retains a directory that differs from it. The earlier text let a second deferred cleanup chain a new capture into `-post`, move the ref and remove the directory. The coordinator decided to follow `main`: I-5, link recovery, repeated cleanup and AC1 below are amended (review classes D5, D11 and D12). Chaining stays only where an unfinished adoption is resumed. The price is that a directory left by a partial removal must be checked and deleted by hand, as on `main`.

## Invariants

- **I-1.** A capture writes only to a private index and to Git's object and ref stores. Checkout files, the real index, sparse patterns and Git configuration stay intact.
- **I-2.** An absent path keeps its staged mode and object ID in the captured tree if its entry has a skip-worktree bit or the active sparse rules exclude it. Any other absent tracked path is a deletion. An empty directory at the path of a file counts as absent. Only entries in the staged tree are protected, so an intent-to-add placeholder never becomes content. Without a pattern file, nothing is excluded.
- **I-3.** Git reads the content of every present regular file or leaf symlink again if its entry has a skip-worktree bit or the active sparse rules exclude it, regardless of cached stat data. A capture fails only on evidence that content could be missing or that presence cannot be decided. Dirty submodules and Git advice do not count as such evidence.
- **I-4.** Adoption refuses a final deletion exactly when a later capture would treat the absent path as protected under I-2. It refuses before the write-start callback and before any write.
- **I-5.** A published candidate is removed only after its capture is reachable through its result ref or `-post` ref and that link is saved in the session. Deferred cleanup never moves a `-post` ref that exists: it removes the directory only if the directory still equals that capture, and otherwise retains it, because an earlier removal attempt can have damaged it. A resumed adoption can capture again, and its update of the ref keeps every earlier capture reachable. HEAD and the staged tree keep their parent positions in every published capture. An unpublished candidate is removed only if it holds no addition or modification. Every refusal keeps the directory and reports the reason.
- **I-6.** On the sparse path, `dirtyCount` is the number of paths that differ between HEAD and the captured tree. Submodule and nested repository protection is evaluated independently and keeps its current contract.
- **I-7.** Once `writeStarted` is set, the backup and the pinned winner are immutable until the pending record is resolved. Before that, adoption has written nothing. A retry then takes a fresh backup of the live checkout under the same ID, because the backup must hold the bytes that this attempt could overwrite. If a write fails and exact restoration cannot be established, the record stays recoverable as uncertain.
- **I-8.** The patch check of an adoption writes nothing for a target that was absent when the apply base was built. An adoption that reports an untouched checkout has left no new file or directory and has removed none.

## Private-index capture

The sparse path applies when an index entry has a skip-worktree bit or sparse checkout is active. Otherwise the capture keeps its present commands, fields and errors (R9). Sparse checkout is active when the effective `core.sparseCheckout` of the worktree is true and the file from `rev-parse --git-path info/sparse-checkout` exists. A missing pattern file means that Git excludes nothing. Any other error while inspecting it fails the capture.

All commands on the private index use `-c core.sparseCheckout=false -c index.sparse=false -c core.ignoreStat=false -c core.fsmonitor=false -c core.untrackedCache=false`. This stops Git from clearing skip-worktree bits by itself, so the bits in the private index alone decide what `status` and `add -A` see.

1. **Seed.** Copy the real index through the shared `private_index` helper, which also clears assume-unchanged in the copy. If it is genuinely absent, use `read-tree HEAD`. Any other access error fails. An unborn checkout behaves as today. Write the staged tree with the options above, before any flag changes. The staged parent keeps its place in the snapshot.
2. **Inventory.** Read `ls-files -v --stage -z`. Fail on malformed output.
3. **Classify.** Classify flagged entries, and with active sparse checkout also the others. Use `lstat` on byte paths, one component at a time, with a cache for parents. Never follow a symlink in a parent. Any error other than `ENOENT` and `ENOTDIR` fails. Each entry gets one class, and all later steps and the deletion preflight read only this class:
   - *content*: a regular file or leaf symlink
   - *gitlink*: a directory at a gitlink path that is empty or holds a repository
   - *missing*: no leaf, a symlink or file at a parent, or an empty directory at the path of a file
   - *obstructed*: anything else, for example a populated directory at the path of a file, or a populated directory without `.git` at a gitlink path
4. **Select excluded entries.** An entry is excluded if it has the bit or the active rules exclude it. Pass the entries without a bit to `git sparse-checkout check-rules -z` with the checkout's own configuration. This also covers a bit that was cleared earlier and all entries of a missing index. The command needs Git 2.41. Its failure has two outcomes. If any entry without a bit is missing or obstructed, the capture fails, because that entry could be a deletion or an unmaterialized path. If all of them are content or gitlink, the capture continues, and step 5 registers every content entry again. This fallback only makes Git read more files. It never marks an entry as excluded and never protects one. It is the only command failure that a capture can handle. A sparse checkout whose missing entries all carry their bit thus works on every Git version supported today.
5. **Prepare flags.** Missing and obstructed excluded entries are protected: set skip-worktree on them. Register excluded content entries again with their mode and object ID through `update-index -z --index-info`. This drops both flags and the cached stat data, so Git reads the content. For an initialized gitlink only clear the bits. Clear assume-unchanged elsewhere as today.
6. **Collect.** Read submodule state with the existing status helper, then run `add -A` and `write-tree`.
7. **Verify.** Fail if one of these holds:
   - a Git command failed or returned malformed output, except a `check-rules` failure that step 4 has handled
   - `add -A` printed `could not open directory` (Git exits with 0; `_env` already fixes the message language)
   - a protected entry of the staged tree does not have its original mode and object ID in the captured tree
   - `ls-files -m -o --exclude-standard -z` still lists a path

   Other messages are ignored, for example about line endings or embedded repositories. Dirty submodule content is not in that list and is still returned as `submoduleDirty`. On the sparse path the candidate-only scan for nested repositories also fails on a traversal error, because Git skips ignored directories without a message.

Snapshot commits are created only after verification.

### Presence cases for excluded paths

| On disk | Result |
|---|---|
| Leaf or parent missing, or an empty directory at the path | The entry is kept. |
| Regular file or leaf symlink, also a dangling one | Git stages content and mode. |
| A symlink or file at a parent, or a populated directory at the path | If Git ignores it, the entry is kept. If not, Git stages it in place of the entry and step 7 refuses, because one tree cannot hold both. No separate ignore check is needed. |
| Uninitialized gitlink, absent or empty | The entry is kept. |
| Populated gitlink directory without `.git` | Refused, because Git would skip its files. |
| Initialized gitlink | Made visible. The existing submodule guards decide. |
| Other file type or an unexpected error | Refused with a bounded path diagnostic. |

An unborn nested repository already makes `add -A` fail. That does not change.

## Adoption and recovery

The backup uses the corrected capture under the existing checkout lock. Its tree feeds the existing overlap check and merge, so hidden edits are merged, refused or left untouched, never overwritten.

**Deletion preflight.** After `final_raw` and the gitlink check, take the final deletions and apply the selection of step 4 with the class *missing* for each path. Files on disk do not change the answer. The entry must be in the destination's staged tree and must have the bit or be excluded by the active rules. A missing index uses the HEAD entries. If any path matches, raise `AdoptPreMutationError` with the paths. The result stays pinned and the session unresolved. A deletion that is already staged, an ordinary in-cone deletion and an intent-to-add path stay adoptable.

**No preimages on disk.** `git apply --index` writes an absent preimage to disk while it is still checking the patch. If a later path then fails, the current code reports an untouched checkout although a file was created. Avoid the write instead of undoing it: before the write-start callback, remove every target from the apply base that is absent on disk but present in the live tree. The patch then adds these files with their full content and mode, and the check phase writes nothing. A file that appears in the meantime fails the check and is not overwritten. The final tree is unchanged, so rollback ownership and pending classification work as they do now. A target that another process deletes between this probe and the patch check is an external edit during adoption. Git then restores the bytes that the backup also holds. This happens today for any path in any repository and does not depend on skip-worktree bits. It stays an existing limit.

**Rollback.** The existing code compares and restores leaves only. It misses a parent directory that Git created before a failed leaf write, and it removes empty parents that existed before. Record the kind, mode, owner and group of every parent together with `pre_disk`. The owner and group of a file, ACLs and extended attributes are not recorded, as before. The untouched check and the check after restoration compare parents as well as leaves. One helper restores the checkout from this record. It first repairs each directory that Git removed, replaced or made again. Which directories the patch empties is determined before the write, because an inode number can be reused. Such a directory has mode 0700 until everything below it matches the record. It then gets its recorded owner, group and mode back, deepest first. If a step fails, the directory stays closed to others. Nothing is written through a link or into a directory that could not be closed. Of the new parents, only empty ones are removed. A directory that Git did not remove is never changed. If a file is replaced by a directory, the result stays uncertain. If a difference remains, the result is uncertain and the pending record and backup stay.

The three-way fallback for old Git captures through the same function and needs no change of its own.

## Candidate removal

- **Published candidate.** For deduplication, read the previous working and staged trees from the pinned result ref. Stored tree IDs give no authority. If the ref is missing, does not resolve to `resultSha` or holds other trees, pin the fresh capture as `-post`, if no `-post` ref exists yet. `resultRef` and `resultSha` keep their values. The captured `repoRoot` must equal the candidate path. `ENOENT`, `ENOTDIR` or another file type at the path mean that the directory is gone. Any other error retains it. A failed removal also writes `snapshotError`.
- **Link recovery.** Every candidate snapshot step starts by reading the `-post` ref from Git. If it exists, set `postCleanupRef` and `postCleanupSha` from it. This holds for deferred cleanup, resume, an ordinary resolution and an abandoned adoption, whether the fresh capture goes to the result ref or to `-post`, and also if the directory is gone. A link that a failed save or a cleared pending record lost is thus restored before a save can authorize a removal. An error while reading the ref retains the directory.
- **Repeated cleanup.** Removal is not atomic, so a timeout can leave a damaged directory that captures without an error. If a `-post` ref exists, deferred cleanup compares both captured trees with it. Equal trees allow the removal. Other trees retain the directory with the reason in `snapshotError`, and the ref stays. This also holds if the directory equals the result again. A session that names a `-post` capture whose ref is gone retains the directory too.
- **Repeated resume.** A resumed adoption keeps the pinned result and captures later edits as `-post`. If the ref already holds the captured trees, reuse it. If the ref holds other trees, commit the captured staged tree again with the previous `-post` commit as an additional last parent, commit the working tree on top of it with the usual parents, and move the ref with a compare-and-swap. The published commit keeps HEAD and the staged index in their present positions, so `<ref>^2` and the last-parent reader still return the current staged tree. The earlier capture is `<ref>^2^2`. The ref name, both fields and their meaning (the latest capture) stay as they are. Trees and fields of a full checkout are the same as today, so this needs no sparse condition.
- **Save before removal.** Deferred cleanup saves the session after each successful capture and before it removes that directory. A `-post` ref is thus always linked from the session, also after an interruption. The window between capture and removal stays per candidate. A later retry finds the directory gone, also after the user deleted it, and keeps the saved fields.
- **Unpublished rollback.** Both rollback sites use one helper. It applies if the main checkout or the candidate is on the sparse path, or if Git does not identify the directory as a worktree of its own. Such a directory is retained if it holds anything except `.git`, because its sparse state is unknown. Otherwise the helper captures the candidate and removes it only if both captured trees differ from the base by deletions at most. An interrupted `git worktree add` therefore still cleans up. A failed capture or any addition or modification retains the directory, and the raised error names path and reason. A directory that holds nothing except `.git` can be removed. For an identified worktree without sparse state on either side, the present rollback applies.
- **Remover.** `remove_worktree` keeps its containment and nested Git checks and gets no sparse check of its own. Its three callers provide the evidence.

A retained unpublished directory uses a general retention error, with `NestedGitRetainedError` as a subclass, so that existing handlers still work.

Lock order stays as it is. External edits between capture and removal remain the limit that the PRD sets.

## Acceptance and delivery

Add `retry/test_sparse_checkout.py` with real temporary repositories, linked worktrees and `isolate_home(self)` as the first fixture action. Register it in `tests/test_observation_isolation.py`. Check content independently with `git show`, `ls-tree` and raw `diff-tree`.

| Criterion | Required evidence |
|---|---|
| **AC1** | An edited excluded file is in `session_diffs`, in the result ref after resolve, and in the result or `-post` ref after deferred cleanup. A historical result without the edit keeps its identity and the rescued bytes go to `-post`. After an interruption between removal and the last save, a second cleanup still returns the `-post` ref. A missing or wrong result ref leads to a new pin. If a removal deletes the edited excluded file and an in-cone file and then times out, a second cleanup retains the directory, the `-post` ref does not move and holds the rescued bytes, and cleanup finishes after the user has deleted the directory. If the save after a cleanup capture fails, a retry links the ref. It removes the directory if it is unchanged and retains it if it differs, also if it equals the result again. Two resumes with different edits leave both captures reachable. The link is also restored if an adoption is refused before its first write after a resume capture and the candidate is then resolved again, and if a pending adoption with an unlinked `-post` ref is abandoned. A full checkout that changes after a failed removal is retained, its fields and ref stay, and `<ref>^2` and `index_tree_sha_of` return the staged tree of the capture. An edit with unchanged size and mtime under `core.trustctime=false` is captured, with the bit set and with the bit cleared under active rules. |
| **AC2** | The same flow for a non-ignored excluded addition. An ignored addition is left out. An explicit snapshot and automatic planning succeed with an excluded addition. |
| **AC3** | AC1 with expected outside files, a manual skip-worktree bit, both flags, non-cone patterns, a sparse index and a cleared bit under active rules. |
| **AC4** | Absent excluded entries stay unchanged with other edits, a sparse index and a missing index. Next to them, an unstaged in-cone deletion is recorded in cone, non-cone, sparse-index and missing-index setups. Staged edits, additions and removals are kept. An absent intent-to-add entry adds nothing, an absent staged empty file is kept, a present intent-to-add file is captured. |
| **AC5** | The main checkout holds an edit and an addition outside the cone. Both are captured. Index bytes, flags, status, patterns, configuration and files are identical before and after. Covers raw names, executable mode and leaf symlinks. `dirtyCount` equals the diff. |
| **AC6** | An unrelated adoption keeps hidden bytes, and the backup holds them. Overlapping changes merge or are refused. The real index is unchanged. After an interruption before the first write and a new hidden edit, a retry keeps that edit and its backup holds it. |
| **AC7** | An excluded edit and an addition are written. Pending classification equals an in-cone control before and after the write. If a later path fails the check, no absent file and no directory is created or removed. If a write fails after an absent file or only its parent was created, rollback restores leaves and parents, an empty parent that existed before survives, and an inexact restoration stays uncertain with its backup. |
| **AC8** | A deletion next to an ordinary edit is refused for present and absent targets, a manual bit, a cleared bit, a missing index and a rename. No callback, no write, session unresolved, result reachable. An unstaged in-cone deletion and an intent-to-add target are adopted. |
| **AC9** | A probe error, an unreadable directory with only new files, failing `check-rules` when an unflagged entry is missing or an empty directory is at its path, a staging failure, an unreadable ignored directory with a nested repository and a failed pin retain the worktree with a reason, and healthy siblings are cleaned. Obstructions, gitlinks and nested repositories follow the table, each with an ignored or harmless counterpart. A hook failure and a later batch failure cover both rollbacks, with clean and partial counterparts. |
| **AC10** | Unchanged retry and panel suites, the new suite, the isolation guard, the installer check against a temporary target, and the acceptance runner with `test_retry test_panel test_sparse_checkout`. |

Every new refusal has a harmless counterpart that must still succeed: a dirty submodule, a line-ending warning, a missing pattern file, a readable ignored directory, and `check-rules` failing while every missing entry has its bit. In the last case, a present excluded file with a cleared bit, the same size and the same mtime must still reach the diff and the pinned ref with its new bytes.

Absent-path tests pass on the baseline. They are regression guards and are recorded separately from real Red tests. Two temporary mutations prove them: seeding a missing index without protection must fail the preservation tests, and protecting every absent path must fail the in-cone deletion tests.

Implement capture first, then adoption, then removal. Measure entry count, subprocesses and elapsed time on a large sparse fixture and compare them with the 30 second subprocess timeout. Keep timing out of the assertions.

Update `skills/t3-retry/SKILL.md`: which sparse edits are captured, the handling of ignored files, when Git 2.41 is needed, what to do after a refused deletion, what to do with a directory that differs from its saved capture, how to read an earlier capture of a resumed adoption, and that hidden edits enter local snapshots and candidates made from them.

The parallel integration landed first. Seeding uses its `private_index` helper, and its lock and prune behavior stay. The bridge still refuses to adopt a candidate with edits outside the sparse rules, although the store now saves them. That is stricter than needed and loses nothing. `nativebridge/` is outside this task.

A code rollback needs no data conversion. Keep all refs, pending records and retained worktrees. While a version without this fix runs, resolve affected sessions with `--keep-worktrees` and do not run deferred cleanup.
