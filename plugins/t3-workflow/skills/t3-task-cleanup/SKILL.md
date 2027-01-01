---
name: t3-task-cleanup
description: Run a safe, task-scoped post-merge wrap-up protocol in T3 Code after all child delegate changes are integrated into the host task branch and tests are green. Enumerates tracked/untracked/ignored files before file-by-file cleanup, verifies authoritative T3 identity & exclusivity before removing ONLY this task's child worktrees, runs dry-run-checked worktree prune, atomically deletes ONLY this task's verified temp branches via update-ref CAS, shuts down/cleans unused session-owned simulators and DerivedData/build outputs, and reports git status and df -h . disk space.
---

# T3 Task Cleanup (`t3-task-cleanup`)

Execute the **Task Wrap-Up Protocol** once — as the **sole host wrap-up step** — **ONLY when explicitly triggered** by:
1. The user directly invoking `/t3-task-cleanup` in this task session, OR
2. The coordinator (`$t3-branch-coordinator`, or `$t3-coordinator-cleanup` in that thread) or active Project Group Dispatcher (`$t3-branch-dispatcher`) sending an authorized wrap-up / pre-`settle` cleanup instruction (carrying `[t3-cleanup:<groupId>:<commandId>]` for grouped tasks) after the user approves wrapping up or settling the task.

> **Never auto-run immediately after PR creation**: keeping warm `DerivedData`, session simulators, and worktrees intact until manual testing passes avoids expensive rebuilds when bugs are found during manual testing. Applies to PR-published, local-only, and `publish-held` modes once wrap-up is explicitly requested. Always save any Step 5.2 replay evidence into the task report BEFORE removing replay helpers.
> - **Grouped local tasks (`local-v2` / `local-direct-legacy`)**: after Step 5 cleanliness & disk verification, publish the single-owner sidecar receipt and attempt atomic wake delivery via read-only group lookup (NEVER write to `groups/<refDigest>.json` or self-report a host `runId`):
>   ```bash
>   python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" group cleanup-receipt \
>     --group "$GROUP_ID" --command "$COMMAND_ID" --thread "$TASK_THREAD_ID" --file "$RECEIPT_JSON" --deliver
>   ```
>   If `delivery.status` is `fallback_host_call` (or without `--deliver`), forward `delivery.hostCall.args` (or the returned `wake` object, unless it is null, via `t3_thread_send(threadId=wake.threadId, mode=wake.mode, clientRequestId=wake.clientRequestId, message=wake.message, freshContext=wake.freshContext)`) and then run `delivery.ackCommand` (`group ack-wake`) so the wake is recorded for the active Dispatcher epoch. Replaying with identical payload is idempotent (preserves original `recordedAt`).
>   If the answer has `findings`, correct the receipt and the rows and publish again in the same run. If the Dispatcher later sends a correction with the marker `[t3-cleanup:<groupId>:<commandId>:fix-<n>]` (`correct_receipt`), work only on its findings, and publish a receipt with `correctionAttempt: <n>` that lists what this run did and what is there now.
> - **Remote grouped tasks (`remote-legacy`)**: include the exact correlation marker `[t3-cleanup:<groupId>:<commandId>]` plus the complete Step 5 cleanliness, worktree/branch/simulator/DerivedData audit, and `df -h .` summary in the final message of the cleanup run so the Dispatcher can verify and record `group cleanup-receipt --from-dispatcher` before `settle`. Answer a correction message with the corrected receipt JSON as the final message of that run.
> - **Legacy standalone coordinator tasks**: report the Step 5 receipt back via `t3_thread_send(..., mode: "queue")` to the coordinator.

**This task's own worktree and branches (cleanup targets).** Only a cleanup that the user started directly (trigger 1) may delete them, and only through Steps 0a and 6. A run that a coordinator or Dispatcher ordered skips Steps 0a and 6: it does the internal steps, keeps its own worktree and branches, and leaves the selected targets to the sender.

## Step 0 — Restore Authoritative Ownership Manifest (`t3-workflow-state.sh`)

Because long tasks may have crossed 1–2 same-thread `freshContext: true` transitions (Stage 1 → Stage 2 → Stage 3), **never assume conversation history alone holds the complete manifest**:

1. Resolve `WORKFLOW_STATE` from this `SKILL.md`'s real path (`../../scripts/t3-workflow-state.sh`), and inspect the worktree-private state file at `$(git rev-parse --git-dir)/t3-workflow-state.json`:
   ```bash
   bash "$WORKFLOW_STATE" check-stage-ready --for cleanup
   bash "$WORKFLOW_STATE" show
   ```
2. **When `STATE_EXISTS=1`**:
   - Treat `ownership.allDelegates[]`, `ownership.replaySlots[]`, `ownership.simulators[]`, `ownership.buildOutputs[]`, and `mergeState` (`postRedHead`/`postRedHeadStatus`, `postBlueHead`/`postBlueHeadStatus`, `activeMergeIntent`) from `t3-workflow-state.json` as the **authoritative manifest** (merging any newer in-thread items recorded after the last write).
   - **Fail-closed gate**: if `check-stage-ready --for cleanup` returns `READY=0` (e.g. `activeMergeIntent` is non-null, any delegate has `terminalState == "active"`, or branch/worktree mismatches), **STOP immediately** — resolve/verify terminal state first and never delete anything while `READY=0`.
3. **When `STATE_EXISTS=0`** (e.g. standalone or small direct task that never initialized `t3-workflow-state.json`):
   - Fall back strictly to items explicitly verifiable from this thread's own records; **never** bulk-scan unknown worktrees, branches, simulators, or `DerivedData`.

---

## Step 0a — Resolve and Prepare the Cleanup Targets (Direct Invocation Only)

Read [cleanup targets](../../references/cleanup-targets.md) first. It has the exact answers. Do this before Step 1, while the worktree is unchanged. Keep `$CHOICE_JSON` and the evidence folder `$D` outside of the worktree.

1. `HOST_ROOT` and `MAIN_ROOT` are defined in Step 2. In the main checkout itself there is nothing to delete: skip Steps 0a and 6.
2. Get the choice. `saved` asks nobody. For `prompt`, ask the user as the reference says, check the answer with `choose`, and save the preference when `save` is not null:
   ```bash
   T3CT="$PLUGIN_ROOT/scripts/t3-cleanup-targets.py"
   python3 -B "$T3CT" prompt --workflow taskCleanup --thread "$T3CODE_THREAD_ID" --worktree "$HOST_ROOT"
   python3 -B "$T3CT" choose --prompt "$PROMPT_ID" --thread "$T3CODE_THREAD_ID" --answer "$ANSWER_JSON"
   ```
3. Collect the evidence on the **same** folder `$D` until `observe` reports no missing requests (repeating `observe` on `$D` up to three times lets unreadable reads terminate as `evidence_unreadable`; use a new folder only if `$D` expired after 15 minutes), then run `prepare`. Add `--target-branch "$TARGET_BRANCH"` to both only when no workflow state exists:
   ```bash
   python3 -B "$T3CT" observe --worktree "$HOST_ROOT" --thread "$T3CODE_THREAD_ID" --evidence "$D"
   python3 -B "$T3CT" prepare --worktree "$HOST_ROOT" --thread "$T3CODE_THREAD_ID" --choice "$CHOICE_JSON" --evidence "$D"
   ```
4. Show the user the three `rows` with their reasons and every path of the inventory, also with a saved preference. A `conditional` row is deleted only if Steps 1 to 5 clear the untracked or ignored files that its `detail` names, and kept otherwise. A conditional local branch goes only after the worktree. The inventory copies of a selected worktree are deleted along with it, also when its row is `keep` now and somebody removes the obstacle before Step 6. Say that a deleted worktree cannot be restored. Keep `operationId` and `mainRoot` for Step 6.
5. If the choice or `prepare` is refused, tell the user the reason and go on without Step 6. For `operation_open`, an earlier cleanup of this worktree is unfinished: use its `operationId` in Step 6.

From here on, commit nothing: a later commit keeps all targets.

---

## Cleanup With an Input Digest (Coordinator Retirement)

`$t3-coordinator-cleanup` compares this Worker before it orders the cleanup. The order then carries a digest of what it compared: `payload.inputDigest` in the frozen command `$(git rev-parse --git-common-dir)/t3-project-groups-v1/commands/<groupId>-<commandId>.json` for a grouped task, or the line `Input digest:` in a message with a marker `[t3-coordinator-cleanup:<plan>:<subject>]`. Without a digest, this section does not apply.

1. **Before you delete, close or patch anything**, run this in the host worktree:
   ```bash
   python3 -B "$PLUGIN_ROOT/scripts/t3-coordinator-cleanup.py" check-inputs --expect "$INPUT_DIGEST"
   ```
2. If it does not print `"unchanged": true`, or cannot run, delete nothing at all. Send the receipt at once, with `gitStatusClean: false`, empty lists and a `summary` that names the reason.
3. If it does, clean up as below, but remove **only** resources of the compared manifest in `t3-workflow-state.json`: its child worktrees, branches, simulators and build outputs. Leave everything that you know only from this thread in place and report it as retained. Without a workflow state the manifest is empty. The rules for each file, HEAD, registration and exclusive use still apply.
4. **Receipt.** A grouped task publishes the normal `group cleanup-receipt`. For a message with the marker, write no group receipt and send no message. End this run with one JSON object, alone or in one fenced `json` block, with exactly these fields:
   ```json
   {"marker": "[t3-coordinator-cleanup:<plan>:<subject>]", "worktreePath": "…", "headSha": "…", "inputsUnchanged": true, "gitStatusClean": true, "removedWorktrees": [], "deletedBranches": [], "retained": [], "diskFreeSummary": "…", "summary": "…"}
   ```

---

## Strict Safety Preconditions (Fail-Closed)

Before deleting ANY file, worktree, or branch, verify ALL four preconditions:

1. **Integration & Green Gate**: All intended child changes are committed on the host's active `<TASK_BRANCH>`, and the final test/verification suite has passed on `FINAL_SHA`.
2. **Terminal Child Delegates (ALL Delegates)**: Every delegate created by this task across **all** steps and generations in `ALL_DELEGATES[]` (worktree Red/Blue across all generations, replaced/cancelled slots, Step 4 shared fixes, Step 4 Arbiter) has reached a verified **terminal** state (never proceed while any delegate is `working`, `starting`, or merely `cancel_requested`).
3. **Authoritative Task Ownership Manifest**: Cleanup applies **ONLY** to items explicitly recorded in THIS task's ownership manifest:
   - Delegate worktrees/branches in `ALL_DELEGATES[]` (`hasWorktree: true`): bound by authoritative T3 `taskId` / `childThreadId` and canonical workspace identity (never self-reported strings alone).
   - Host-created replay helpers in `REPLAY_SLOTS[]` (`owner: "host-helper"`): no delegate ID required; bound by host-recorded canonical worktree path, branch, `headSha`, and `disposition: "replay-evidence-saved"`.
   - Session simulators in `SIMULATORS[]`: recorded with `udid`, `hostId` (if opened via T3 Device panel), `origin` (`"session-created"` vs `"pre-existing"`), and `openedInDevicePanel` (`true`/`false`).
   - Session build/DerivedData outputs in `BUILD_OUTPUTS[]`: explicit session-owned `--output-dir`, `-derivedDataPath`, or `derived-data-*` paths created exclusively by this task. A row with `source: "hook"` only says that a command named this path. It is no proof of exclusive use.
   - **NEVER** bulk-scan or delete worktrees, branches, simulators, or `DerivedData` belonging to other sessions (other `~/.t3/worktrees/`, `.codex/worktrees/`, `.claude/worktrees/`, `orca/workspaces/`, global `~/Library/Developer/Xcode/DerivedData/`, or shared `/tmp/*.lock` kernel flock files).
   - **NEVER** remove the main repository checkout root. Never remove the host's own active worktree (`realpath "$(git rev-parse --show-toplevel)"`) yourself: it stays without a selection or with a failed check, and otherwise only the command of Step 6 removes it.
4. **Protected Branch Denylist**: NEVER delete `main`, `master`, `<TARGET_BRANCH>`, or any branch checked out in any remaining worktree. In Steps 1 to 5 the same holds for the host's active `<TASK_BRANCH>`: it stays without a selection or with a failed check, and otherwise only the command of Step 6 deletes it.

---

## Step 1 — File-by-File Cleanup of Task `.tmp/` & Debug Temp Files (No Blind `rm -rf`)

1. Enumerate tracked, untracked, AND **every individual ignored file** (using `--ignored=traditional`, NEVER `--ignored=matching`, which collapses ignored directories like `node_modules/` into a single line and hides nested unknown files):
   ```bash
   git status --porcelain=v1 --untracked-files=all --ignored=traditional --ignore-submodules=none
   ```
   Also list every file inside `.tmp/` explicitly (`find .tmp -mindepth 1` if `.tmp/` exists).
2. Evaluate **each file individually**:
   - Confirm it is NOT tracked (`git ls-files --error-unmatch "<file>"` fails).
   - Confirm it was **created by this task** and is expendable (temporary debug script, debug log, temporary scratch artifact).
   - **Preserve** any `.trellis/` artifact, review ledger, pre-existing user file, local config, acceptance evidence, or any directory/file whose full contents cannot be individually enumerated and attributed to this task.
3. Delete ONLY the confirmed expendable files **file-by-file** (`rm -- "<file>"`), recording every deleted path.
4. Remove `.tmp/` (and any empty temp subdirectories) ONLY via `rmdir` after confirming they are **completely empty**. If non-task/unknown files remain inside `.tmp/`, keep them and report them.

---

## Step 2 — Identity-Bound Child Worktree Removal & Scoped Prune

1. Resolve authoritative host Git identity:
   - `HOST_COMMON_DIR=$(realpath "$(git rev-parse --git-common-dir)")`
   - `MAIN_ROOT=$(realpath "$(git worktree list --porcelain | awk '/^worktree /{print substr($0,10); exit}')")`
   - `HOST_ROOT=$(realpath "$(git rev-parse --show-toplevel)")`
2. For each worktree entry in THIS task's ownership manifest (`ALL_DELEGATES[]` where `hasWorktree: true`, plus `REPLAY_SLOTS[]`):
   - **Disposition check**: only remove entries marked `integrated`, `ported`, `approved-discard`, or `replay-evidence-saved`. If marked `retain` or unverified, **keep and report**.
   - **Exclusivity & identity verification BEFORE removal**:
     1. For delegate slots (`ALL_DELEGATES[]`): confirm `taskId` / `childThreadId` is in a terminal state with no queued/active runs, and verify no other session, terminal, or concurrent writer holds/uses that checkout. For host helpers (`REPLAY_SLOTS[]`): confirm `owner: "host-helper"` and host no longer uses that checkout.
     2. Canonicalize `TARGET_PATH=$(realpath "$RAW_PATH")` (if path no longer exists, record `already-reclaimed` and skip removal).
     3. Verify `TARGET_PATH != MAIN_ROOT` and `TARGET_PATH != HOST_ROOT`.
     4. Verify `TARGET_PATH` is registered in `git worktree list --porcelain` AND `realpath "$(git -C "$TARGET_PATH" rev-parse --git-common-dir)" == "$HOST_COMMON_DIR"`.
     5. Verify `git -C "$TARGET_PATH" rev-parse HEAD` equals the entry's recorded `headSha` (and branch matches recorded `branch` if attached).
     6. Enumerate **every** tracked, untracked, AND individual ignored file inside the child worktree:
        ```bash
        git -C "$TARGET_PATH" status --porcelain=v1 --untracked-files=all --ignored=traditional --ignore-submodules=none
        ```
        Inspect file-by-file: if `HEAD` has unseen commits beyond `headSha`, OR ANY modified/untracked/ignored file or directory cannot be completely enumerated and confirmed as expendable task/build output (e.g. local configs, logs, user evidence, opaque ignored directories), **KEEP the worktree and report it** instead of `--force` wiping it.
     7. **Exclusivity gate**: if exclusive ownership across concurrent checkouts/writers cannot be proven through removal, **keep and report** rather than force-deleting.
   - Only once all checks pass, remove it:
     ```bash
     git worktree remove --force "$TARGET_PATH"
     ```
     and verify `TARGET_PATH` is no longer listed in `git worktree list --porcelain`.
3. **Scoped `git worktree prune` (respects `retain` & unrelated sessions)**:
   - Run dry-run first:
     ```bash
     git worktree prune --dry-run --verbose
     ```
   - Execute global `git worktree prune` **ONLY** when candidate membership is stable (serialized) AND **every** dry-run candidate both:
     1. Matches a registered entry in THIS task's ownership manifest, AND
     2. Has an approved removable disposition (`integrated`, `ported`, `approved-discard`, or `replay-evidence-saved` — **NEVER** `retain` or unverified, even if temporarily unmounted/inaccessible!).
   - If dry-run lists ANY candidate outside this task's manifest OR any `retain`/unverified entry, **do NOT run global `git worktree prune`** — report the dry-run output and preserve registrations.

---

## Step 3 — Atomic Deletion of THIS Task's Verified Temporary Branches

Only evaluate temporary branches recorded in THIS task's ownership manifest (after Step 2 has removed/detached their worktrees):

1. Reject any branch on the Protected Branch Denylist (`main`, `master`, `<TARGET_BRANCH>`, active `<TASK_BRANCH>`, or checked out in any remaining entry of `git worktree list --porcelain`).
2. Skip cleanly if `refs/heads/$TEMP_BRANCH` no longer exists.
3. Read `CURRENT_TIP=$(git rev-parse --verify "refs/heads/$TEMP_BRANCH")` and verify integration/disposition:
   - **Standard Git merge / ancestor**: `git merge-base --is-ancestor "$CURRENT_TIP" HEAD` succeeds AND `CURRENT_TIP == entry.headSha`.
   - **Audited net-patch integration** (e.g. `t3-tdd-adversarial` Step 3, including post-rebase re-mapped commits):
     - Verify `CURRENT_TIP == entry.headSha` (exact audited SHA) AND the recorded integrated commit (`POST_RED_HEAD` / `POST_BLUE_HEAD`, or its verified post-rebase equivalent SHA — NOT `invalidated`) is an ancestor of `HEAD`.
     - If a rebase occurred and equivalence was not re-proven (marked `invalidated`), **keep the branch and report**.
   - **Approved-discard replaced generation / completed replay helper**: `CURRENT_TIP == entry.headSha` and disposition is explicitly `approved-discard` or `replay-evidence-saved`.
   - If `CURRENT_TIP != entry.headSha` (unseen commits appeared after audit), **STOP and retain the branch**.
4. **Exclusivity + Atomic CAS ref deletion**:
   - Confirm exclusive ownership (no concurrent session/worktree can check out or write `$TEMP_BRANCH` during deletion); if exclusivity cannot be proven, **retain the branch and report**.
   - Never run non-atomic `git branch -D "$TEMP_BRANCH"` after checking the tip; delete atomically with expected old-OID check:
     ```bash
     git update-ref -d "refs/heads/$TEMP_BRANCH" "$CURRENT_TIP"
     ```
     (Fails safely without deleting if the ref moved concurrently.)

---

## Step 4 — Close/Clean Session Simulators & Session-Owned `DerivedData` / Build Outputs

Run BEFORE the final `df -h .` check so reclaimed disk space is reflected accurately.

### 4a. Simulators (`SIMULATORS[]`, strictly host-bound by `(hostId, udid)`)
Never shut down, erase, or delete any simulator not explicitly recorded in THIS session's `SIMULATORS[]`, and never touch a simulator while any other session, T3 thread, or runner is using it. **Every check and every shutdown/delete action MUST stay bound to the recorded `hostId`** (`"local"` for this machine; explicit remote `hostId` for SSH/remote hosts) — **NEVER run local `xcrun simctl shutdown/delete "$UDID"` for an entry whose `hostId != "local"`** (a colliding UDID on this machine could belong to a different local device!).

1. **Check exclusivity on the recorded `hostId` before shutting down or deleting any `(hostId, udid)`**:
   - Confirm no delegate in `ALL_DELEGATES[]` or test-runner process owned by this task is still active.
   - Check `device_list(hostId: "<hostId>")` (for T3 Device-panel attachments), active processes (`ps` on `"local"`), and any repo simulator lock (e.g. non-blocking probe on `/tmp/kenotex-apple-tests-<uid>.sim-<UDID>.lock` on `"local"` — **NEVER delete lock files in `/tmp`**).
   - If another session/runner holds the lock or uses `(hostId, udid)`, or exclusivity on that exact host cannot be proven:
     - If attached to THIS thread's Device panel, detach safely without power-off: `device_close(deviceId: "<UDID>", hostId: "<hostId>", shutdown: false)`.
     - Otherwise leave untouched and report `retained (in-use or exclusivity unverified on <hostId>)`.
2. **When exclusive to this session on the recorded `hostId`**:
   - **Pre-existing simulator (`origin: "pre-existing"`)**: **NEVER `xcrun simctl delete` or `erase`**.
     - If opened via T3 Device tools: close & shut down via `device_close(deviceId: "<UDID>", hostId: "<hostId>", shutdown: true)`.
     - If `hostId == "local"` and booted solely by a local test runner without T3 Device tools: shut down cleanly (`xcrun simctl shutdown "<UDID>"`), never delete.
     - If `hostId != "local"` and not opened via T3 Device tools: do NOT run local `xcrun simctl`; retain and report unless explicitly executed on that exact remote host.
   - **Session-created ephemeral simulator (`origin: "session-created"`, e.g. created via `xcrun simctl create` for this session's test run)**:
     - If opened in this thread's Device panel: call `device_close(deviceId: "<UDID>", hostId: "<hostId>", shutdown: true)` first.
     - If `hostId == "local"`: shut down (`xcrun simctl shutdown "<UDID>"`, ignoring already-shutdown), then delete ONLY this session-created local device (`xcrun simctl delete "<UDID>"`).
     - If `hostId != "local"`: **NEVER run local `xcrun simctl shutdown/delete`** — retain and report unless explicitly routed to that exact remote host.

### 4b. Session-Owned `DerivedData` & Build/Test Output Roots (`BUILD_OUTPUTS[]`)
Each Apple platform build leaves ~5–9 GB of `DerivedData`. Clean ONLY paths explicitly recorded in `BUILD_OUTPUTS[]` as created exclusively by this task:

1. **Evidence-first**: verify all required acceptance evidence (`summary.json`, screenshots, step-traces, logs) has already been saved/cited in the task report before removing any run directory.
2. **Safety & exclusivity check per recorded path**:
   - Canonicalize `OUT_PATH=$(realpath "$RAW_OUT")` (skip cleanly if already absent).
   - Reject unsafe targets: NEVER delete `/`, `$HOME`, `MAIN_ROOT`, `HOST_ROOT`, global `~/Library/Developer/Xcode/DerivedData` itself, or any kernel lock file under `/tmp/*.lock`.
   - Verify no active `xcodebuild` / test runner holds the output-root lock (e.g. non-blocking probe on `"$OUT_PATH/.kenotex-runner.lock"` if present) and no live process references `$OUT_PATH`. If busy or exclusivity cannot be proven, **retain and report**.
3. List the registered outputs and the managed build root with sizes and lock state ([build outputs](../../references/build-outputs.md)). It changes nothing:
   ```bash
   python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" build-outputs
   ```
   `verdict: "keep"` means retain. `verdict: "candidate"` is not permission to delete: the checks above still decide. Never delete anything with `class: "evidence"`, and never scan or delete a managed root whose `root.status` is `unproven`.
4. Remove the verified outputs and record each path and its reclaimed size. Then set the row of each output with `upsert-build-output` to what is on the disk now: `cleaned` if the path is gone, `retained` if it exists.
5. Take `draft` from a second `build-outputs` call into the receipt. Add an entry with `deleted` and `reclaimedBytes` for each path that you removed, and a `reason` to every `retained` entry. Check the file with `build-outputs --receipt "$RECEIPT_JSON"` until `findings` is empty. A `retained` entry with a reason is always a valid result, so never delete something only to remove a finding.

---

### 4c. Registered Exclusive Resources (`<git-common-dir>/t3-peer-inquiry-v1/owned/*.json`)
Skip this when the folder is absent. A settled cleanup together with the lifetime `task` tells other coordinators that nobody needs the resource any more, so leave no open question here. For each record of THIS worktree with the lifetime `task` ([peer inquiry](../../references/peer-inquiry.md), section 5):

1. **Process of a port**: if PID and start time are still the recorded ones and this task started it, stop exactly that process. Otherwise leave it alone and report it.
   **Lockfile**: an unchanged file can still be in use. Let the program that this task started end in its normal way, which usually removes its lockfile. Never remove a remaining file yourself. Leave it in place and report it. When another coordinator needs it, `t3-peer-inquiry.py answer` can remove it after all of its checks.
2. If a person still needs it, run `python3 -B "$PLUGIN_ROOT/scripts/t3-peer-inquiry.py" register --kind KIND --id ID --lifetime keep --reason TEXT` in the same worktree instead.
3. Never edit or delete a record, and never touch a resource of another worktree.

---

## Step 5 — Final Cleanliness & Disk Space Report

Run in the host workspace:

```bash
git status --short --branch
df -h .
```

Also verify via `git worktree list --porcelain` that none of this task's removed child worktrees remain registered. If `t3-workflow-state.json` exists, update cleaned item dispositions and patch `stage: "cleaned-up"` via `bash "$WORKFLOW_STATE" patch` (the file lives inside Git metadata outside the working tree, so `git status` remains clean while preserving post-cleanup audit history).

Report concisely in **English** when returning the completion receipt/message to the coordinator or dispatcher (only direct standalone `/t3-task-cleanup` replies to a human user match the user's language):
1. **Workspace cleanliness**: exact `git status --short --branch` output, active branch, and `FINAL_SHA`.
2. **Disk space**: exact `df -h .` line (filesystem size, used, available, capacity).
3. **Cleanup audit**:
   - Files removed file-by-file (exact paths, or `none`) and whether `.tmp/` was empty & removed via `rmdir`
   - Child worktrees removed (paths + `taskId`) + `git worktree prune --dry-run` / prune outcome + any retained/already-reclaimed worktrees
   - Temporary branches atomically deleted via `update-ref -d` (names + verified `EXPECTED_TIP_SHA` + basis) and any retained branches
   - Simulators closed/shut down/deleted (UDID + `origin` + method: `device_close` / `simctl`) and any retained simulators (with reason)
   - Session-owned `DerivedData` / build output roots removed (paths + approximate reclaimed size) and any retained roots with their reason (`buildOutputs[]` of the receipt)
   - Registered exclusive resources stopped, kept with a reason, or left alone (kind + ID)

---

## Step 6 — Delete the Selected Targets (Direct Invocation Only, Last Command)

Only after Step 0a prepared an operation, and after Step 5 is complete: every audit result is captured, the workflow state is updated, and no process of this task works in the worktree any more. The executor repeats every check itself. Never delete the worktree or a branch in another way when it keeps them.

1. Record that the internal cleanup and its audit are complete. Every operation with a selected target needs this record of its own, also when the workflow state already says `cleaned-up`, and never before Step 5 has ended. Then collect fresh evidence into a new folder outside of the worktree, with the host results of its `missing` requests:
   ```bash
   python3 -B "$T3CT" audited --operation "$OPERATION_ID"
   python3 -B "$T3CT" observe --operation "$OPERATION_ID" --evidence "$D"
   ```
2. Run the executor from the main checkout as the **last** command of this session, with absolute paths:
   ```bash
   cd "$MAIN_ROOT" && python3 -B "$T3CT" run --operation "$OPERATION_ID" --evidence "$D"
   ```
   On `evidence_needed` repeat `observe` and `run` from `MAIN_ROOT` with a new folder, because an earlier target can be deleted already. On `audit_not_recorded` nothing was changed: finish Steps 1 to 5 with their audit first, then record `audited` and repeat. After `finished` run no further command in the worktree.
3. Report the Step 5 results and the three rows with their reasons. If the worktree was deleted, tell the user that the worktree is gone and to close or archive this thread.
4. If the run of step 2 was interrupted, `resume` finishes it later from the main checkout. `audit_not_recorded` means the same there. Give the user the operation ID:
   ```bash
   cd "$MAIN_ROOT" && python3 -B "$T3CT" resume --operation "$OPERATION_ID" --evidence "$D"
   ```
