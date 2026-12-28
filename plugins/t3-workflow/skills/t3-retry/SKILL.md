---
name: t3-retry
description: Create dual-dimensional breakpoints (context runId/checkpoint + hidden Git tree snapshot), batch-fork multiple models from a chosen anchor with optional isolated worktrees, compare and adopt the winning result, and record structured comparison metrics that feed into $t3-insights and $t3-model-settings. 在对当前模型结果不满意时打断点/快照、批量选模型并发 Fork 重试、对比采纳并沉淀量化数据。
---

# T3 Retry — Breakpoints, Batch Fork & Comparison Metrics

Resolve `PLUGIN_ROOT` two levels above the **real** directory containing this `SKILL.md` (`RETRY="$PLUGIN_ROOT/scripts/t3-retry.py"`).

## Core Principles

- **Immutable dual-dimensional breakpoints**: every breakpoint freezes **both** an immutable T3 conversation anchor (`runId` or `checkpointId` — never dynamic `latest_stable`) and a hidden Git tree ref (`refs/t3-snapshots/<id>`) seeded from the real Git index without modifying the user's working tree or staging index.
- **Native T3 Code compatibility & strict workspace isolation**:
  - `mode: "readonly"` (`dispatchKind: "fork"` — Q&A, planning, review, HTML UI mockups): uses native `t3_thread_transfer(action: "fork", sourcePoint: ...)` + `t3_thread_configure` + `t3_thread_send(message: session.dispatchPrompt)`. Because forks inherit the parent checkout, `session.dispatchPrompt` wraps the original request with an explicit read-only guardrail forbidding working-tree, index, or Git ref edits; retries that actually edit code MUST use `mode: "worktree"`.
  - `mode: "worktree"` (`dispatchKind: "worktree_launch"` — code-modifying retries): because `t3_thread_transfer(fork)` inherits the parent checkout, `t3-retry.py` allocates an isolated temporary worktree per candidate under `<git-common-dir>/t3-retry-worktrees/<session>/<candidate>` and emits `candidate.workspaceStrategy` (`{"type": "existing_worktree", "worktreePath": "..."}`). Dispatch each candidate with **`t3_thread_launch(workspaceStrategy: candidate.workspaceStrategy, modelSelection: candidate.modelSelection, message: ...)`** carrying a structured context brief + the exact retry prompt, then call `t3_thread_read` to verify `thread.worktreePath == candidate.worktreePath` BEFORE treating the run as isolated. Never rely on prose-only path instructions on a shared checkout.
- **Metrics feedback loop**: resolving a session automatically writes a redacted `comparison` event (hashed provider/model, allowlisted role/problem/reason/outcome, no prompt or source text) into `~/.t3-workflow-observations/` when local metrics collection is enabled (`T3_WORKFLOW_METRICS=1` or Global metrics setting in `/t3-model-settings`).

A stage handoff, a failed check or an interrupted transport never automatically starts a model comparison. Retry only at user request. A fork with inherited context cannot stand in for an independent judge, Red or CR reviewer. Keep each candidate within its original role paths. A winner is not a test pass or publication approval. After adoption inspect actual working tree and index deltas, even with unchanged HEAD. Resolve uncertain adoption before retrying. For any applied change recheck ownership, affected tests and review on the resulting commit. Rejected and verified zero-diff candidates require no additional validation runs.

## Workflow

### 1. Capture a breakpoint or open the interactive Retry Panel

**Embedded view first (only instead of the panel in item 3).** Run `python3 -B "$PLUGIN_ROOT/scripts/t3-native-bridge.py" capability`. Only when it prints `"mode": "embedded"`, pipe `{"version": 1, "threads": [{"threadId": "<current thread ID>", "projectId": null, "checkout": "<absolute checkout path>"}]}` once to the same script with `register-context`. Only on `registered` with an empty `skipped`, point the user to **Retry** in the embedded Yoyo view and open no panel. For every other mode or outcome, if the checkout was skipped, if the command is missing or fails, or if the user asks for the panel, do exactly what follows.

1. Call `orchestrator_capabilities` once per thread (if not already fetched) and read current thread history via `t3_thread_read(threadId: <THIS_THREAD_ID>, limit: 10)` to obtain concrete `recentRuns` (`runId`, `ordinal`, `providerInstanceId`, `model`).
2. **Quick breakpoint in chat** (always pass a concrete `--run-id` or `--checkpoint-id`; pass `--origin` ONLY from the verified `recentRuns` entry for `$ANCHOR_RUN_ID`, omitting `@effort` unless verified for that exact run, plus `--prompt` so eval export stays replayable):
   ```bash
   python3 -B "$RETRY" snapshot --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID" \
     --run-id "$ANCHOR_RUN_ID" --origin "$ANCHOR_PROVIDER/$ANCHOR_MODEL" \
     --prompt "$ORIGINAL_REQUEST" --label "$LABEL"
   ```
3. **Interactive Retry Panel (recommended for batch model selection & adoption)**:
   Save live `capabilities` and `recentRuns` to private temporary files outside the checkout, launch with `--t3-preview` (checking `preview_status` first; fall back to `open-external` with the same JSON on stdin, or `--no-browser`, if T3 Browser is unavailable), pass the `environment-port` JSON unchanged to `preview_open`, and remove temporary files afterward. Only pass `--origin` + `--origin-run-id` from the **same** verified run entry (and omit `@$RUN_EFFORT` whenever that run's effort is not directly confirmed, so current thread effort is never attributed to a historical run):
   ```bash
   python3 -B "$RETRY" open --t3-preview --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID" \
     --capabilities "$CAPS_JSON" --runs "$RUNS_JSON" \
     --origin "$RUN_PROVIDER/$RUN_MODEL" --origin-run-id "$VERIFIED_RUN_ID"
   # Append @$RUN_EFFORT to --origin ONLY when $RUN_EFFORT is directly verified on $VERIFIED_RUN_ID.
   ```

### 2. Plan & dispatch a batch retry

`Run /t3-retry for existing session <ID>. Dispatch its pending candidates only. Do not create another session.` comes from the embedded view. Read that session with `list` and start at item 2. Never plan a new one for it.

1. Either read the session the user created in the panel (`python3 -B "$RETRY" list --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID"`) or create one directly:
   ```bash
   python3 -B "$RETRY" plan-session --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID" \
     --snapshot-id "$SNAP_ID" --mode worktree --role HOST --problem debugging --reason buggy_code \
     --prompt "$RETRY_REQUEST" \
     --candidate "claudeAgent/claude-opus-5-5@high" --candidate "codex/gpt-6.2-sol@xhigh"
   ```
2. For each candidate slot in `session.candidates[]` (run all candidates in parallel):
   - **Always claim occupancy once BEFORE launching** via `python3 -B "$RETRY" bind-candidate --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID" --session-id "$SESSION_ID" --candidate-id "$CID" --status running` (strictly one-shot `pending -> running`; also rejects legacy sessions with an empty `session.prompt`—if rejected, recreate the session with a non-empty request; abort launching that slot if claiming fails so no two models ever share one worktree).
   - **If `candidate.dispatchKind == "fork"` (`mode: "readonly"`)**:
     1. `t3_thread_transfer(action: "fork", threadId: <THIS_THREAD_ID>, sourcePoint: session.sourcePoint, title: "[Retry <session.id>] <alias>")`
     2. `t3_thread_configure(threadId: <FORK_THREAD_ID>, modelSelection: candidate.modelSelection)`
     3. Bind `threadId`/`threadLink` via `t3-retry.py bind-candidate` (returns `sessionCancelled: true|false` read under the store lock; if `sessionCancelled == true`, do NOT call `t3_thread_send` and immediately bind `--status cancelled`), otherwise start with `t3_thread_send(threadId: <FORK_THREAD_ID>, message: session.dispatchPrompt)` (never raw `session.prompt`, so the shared checkout stays read-only).
   - **If `candidate.dispatchKind == "worktree_launch"` (`mode: "worktree"`)**:
     1. `t3_thread_launch(title: "[Retry <session.id>] <alias>", modelSelection: candidate.modelSelection, workspaceStrategy: candidate.workspaceStrategy, message: "<concise context brief from anchor run + session.prompt>")`
     2. Call `t3_thread_read(threadId: <CHILD_THREAD_ID>, limit: 1)` and confirm `thread.worktreePath == candidate.worktreePath` (abort if unbound).
     3. Bind `--thread-id ... --thread-link ...` via `t3-retry.py bind-candidate` (allowed once even if the session was cancelled mid-launch so the thread stays traceable until terminal status is recorded and worktrees can be cleaned up).
3. Wait for all candidate runs (`t3_thread_wait`), inspect outputs and worktree diffs (`python3 -B "$RETRY" diff ...`), bind terminal status (`completed`/`failed`/`cancelled`), timing, and summary via `bind-candidate`, and present a concise side-by-side comparison (keeping `alias` blinded when `session.blind == true` until the user decides).

### 3. Adopt winner, iterate or export for Phase 2 private evals

1. When the user picks a winner (or rejects all to iterate from a new/existing breakpoint):
   ```bash
   python3 -B "$RETRY" resolve --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID" \
     --session-id "$SESSION_ID" --outcome selected --winner-id "$CAND_ID" --adopt
   ```
   - `--adopt` automatically takes a safety backup snapshot (`refs/t3-snapshots/preadopt-*`) before applying the winning patch and cleans up all temporary retry worktrees.
   - **Nested Git repo / submodule boundary**: parent snapshots capture superproject trees only (never child `.git` objects or submodule working trees). Any candidate worktree containing initialized nested `.git` directories or added/changed/removed gitlink entries refuses automatic adoption (fail-closed) and is **retained** during cleanup for manual inspection.
   - **Sparse-checkout boundary** (cone or pattern rules, and paths with a manual skip-worktree bit):
     - Captures include edits and non-ignored additions that are on disk outside the sparse rules. Such hidden edits of the main checkout therefore enter local snapshots and the candidates made from them. Absent paths keep their indexed content and never count as deletions. Ignored files are left out, as everywhere else.
     - A capture that could be incomplete fails, and the candidate is **retained** with the reason in `snapshotError`. Git 2.41 or later is needed for this only if a tracked path without a skip-worktree bit is absent or replaced by a directory, for example after an unstaged deletion or with a missing index file.
     - Adoption refuses to delete a path that the checkout would still read as unmaterialized. Nothing is written, the session stays unresolved and the result stays pinned. Include the path with `git sparse-checkout add <dir>` (or clear a manual bit with `git update-index --no-skip-worktree <path>`) and resolve again, or stage the deletion yourself with `git rm --cached --sparse <path>`.
     - While sparse rules are active, adopting a result that deletes or renames a tracked path without a skip-worktree bit also needs Git 2.41 or later, even if every file is present. Upgrade Git, or stage the deletion as above, and resolve again.
   - **Repeated cleanup**: `postCleanupRef` names the edits that were saved after the result. A later cleanup never moves it. If the directory then differs from it, for example after an interrupted removal, the directory is **retained** with the reason in `snapshotError`. Compare it with the ref, save what you still need, delete the directory and clean up again.
   - If an unfinished adoption was resumed more than once, `postCleanupRef` names the latest capture and `<postCleanupRef>^2^2` the previous one (`^1^1` in a repository without commits).
   - Optionally call `t3_thread_transfer(action: "merge_back", threadId: <WINNING_FORK_THREAD_ID>, targetThreadId: <THIS_THREAD_ID>)` when the user wants the winning conversation context merged back into the main thread.
2. To continue iterating until satisfied, create a new snapshot from the adopted state or pick an earlier snapshot/fork point and repeat Step 2 with `attemptRound + 1`.
3. To prepare a representative failure case for a Phase 2 private benchmark repository, run:
   ```bash
   python3 -B "$RETRY" export-eval --repo "$REPO_ROOT" --thread "$THIS_THREAD_ID" --session-id "$SESSION_ID"
   ```
4. View aggregated win rates and replacement flows in `/t3-insights` (`comparisons` view) and apply personal recommendations in `/t3-model-settings`.
