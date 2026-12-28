# T3 TDD Adversarial — Recovery, Failure Triage, Replay & Rebase Reference (On-Demand Only)

Read the relevant section of this file **ONLY** when triggered by:
- **Section A**: mid-flight shared manifest/dependency change requiring new `CONTRACT_SHA_NEW`.
- **Section B**: resuming Step 3 after an interruption/crash.
- **Section C**: Step 4 test failures requiring serial root-cause triage or Arbiter ruling.
- **Section D**: Step 5.2 `compute-red-tree` mismatch requiring isolated contract-stub replay.
- **Section E**: Step 5.3–5.4 rebase SHA remapping, exact PR-diff coverage fallback, or `gh` PR fallback.

---

## Section A — Mid-Flight Shared-Manifest Evolution & Multi-Generation Slots

If Blue or Red discovers a required manifest/dependency/new-target change mid-flight, they MUST stop and report to host (never edit frozen files). When host updates shared manifests on `CONTRACT_SHA_NEW`:
1. Cancel every obsolete running slot via `task_cancel`, confirming each reaches **terminal state** (not merely `cancel_requested`) before launching replacements.
2. Record every generation in `ALL_DELEGATES[]` via `upsert-delegate` with explicit `disposition` (`ported`, `approved-discard`, or `retain`).
3. For already-finished prior-generation slots, either re-dispatch from `CONTRACT_SHA_NEW` or explicitly port their audited net patch onto `CONTRACT_SHA_NEW` (`ported`) and re-run the full allowlist + compilation/Red-light audit before merging.

---

## Section B — Crash-Safe Resume Check (Linked-Worktree Aware)

When resuming Step 3 after interruption, NEVER check literal `.git/MERGE_HEAD` (in a linked worktree `.git` is a file). Inspect ALL Git in-progress markers via `git rev-parse --git-path`: `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `BISECT_LOG`, `rebase-merge`, `rebase-apply`, plus `git status --porcelain=v1 --untracked-files=all --ignore-submodules=none`. Resolve/abort any in-progress Git op first.

Then recompute the patch hash of `git diff --binary "$CONTRACT_SHA" "$ACTIVE_MERGE_INTENT.sourceSha"` and verify it equals `ACTIVE_MERGE_INTENT.patchHash` before classifying:
1. **Unapplied**: `HEAD == preHead` and clean tree/index → safe to apply.
2. **Staged**: `HEAD == preHead` and `git write-tree == expectedTreeHash` with no unexpected unstaged edits → safe to commit, then run post-commit allowlist audit.
3. **Committed**: `HEAD` parent `== preHead` and `HEAD^{tree} == expectedTreeHash` → run post-commit allowlist audit (`git diff --name-status -z --no-renames "$preHead" HEAD`) + clean-tree check, record `POST_*_HEAD`, clear `ACTIVE_MERGE_INTENT`, and advance.

If `patchHash` mismatches or unexpected edits exist, preserve workspace and stop to inspect.

---

## Section C — Step 4 Serial Root-Cause Triage & Fix Loop (Max 3 Logic Rounds)

Keep one entry per issue in the existing task checklist. Record owner, next action, acknowledgment and result. A transfer remains Host-owned until accepted. Re-run failed IDs **and** the actual patch impact, including retained behavior and consumers (see [test scope](test-scope.md)). A shared delegate must never switch HEAD via checkout, switch branches, reset or rebase. Use read-only Git comparisons. Verify branch and pre-fix ancestry, then audit the actual patch with `audit-patch --before <pre-fix-sha>`. Stop on drift and preserve other work.

Classify every failure BEFORE delegating (1 logic round = 1 serial fix + host audit + test re-run):
1. **Environment / runner failure** (simulator lock, flaky infra): fix directly without blaming Blue/Red (does not consume a logic round).
2. **Implementation bug / contract violation** (default):
   - Record `BEFORE_SHA=$(git rev-parse HEAD)` & `TASK_BRANCH=$(git branch --show-current)`.
   - Delegate serially to `BLUE` (`role: "implementation"`, `isolation: "shared"`), registering via `upsert-delegate` (`hasWorktree: false`). Instruct Blue: edit Blue allowlist ONLY, never weaken tests, commit cleanly.
   - **Host-side audit BEFORE running tests**: confirm terminal state, verify `ACTUAL_HEAD=$(git rev-parse HEAD)` & branch `== TASK_BRANCH` & `is-ancestor "$BEFORE_SHA" "$ACTUAL_HEAD"`, run `git status --porcelain=v1 --untracked-files=all --ignored=traditional --ignore-submodules=none` (zero modified/staged/untracked/dirty submodule entries; all ignored files known build outputs), audit `git diff --name-status -z --no-renames "$BEFORE_SHA" "$ACTUAL_HEAD"` strictly against Blue allowlist.
3. **Test bug / fixture error contradicting written contract**: fix via host or `RED` (`isolation: "shared"`, registered via `upsert-delegate`), run identical host-side audit strictly against Red allowlist, log why test violated contract. Never weaken valid contract assertions.
4. **Clarification vs substantive spec change**: clarifying settled design ambiguity is allowed; substantive behavioral/scope changes MUST return to `/t3-tri-plan` or explicit user approval.
5. **Arbiter & cap**: max 3 logic rounds; if deadlocked after Round 2, optionally invoke read-only `ARBITER` (`role: "review"`, `isolation: "shared"`, registered via `upsert-delegate`, briefed and replying in **English**). If unresolved after Round 3, stop and report conflict + state + logs in English to the coordinator/dispatcher (or in the user's language in standalone mode).

---

## Section D — Step 5.2 Isolated Contract-Stub Replay Helper

Triggered whenever `compute-red-tree` on candidate `HEAD` differs from `mergeState.lastRedInputTree`:
1. Create an isolated temporary worktree (`upsert-replay` into `REPLAY_SLOTS[]`, `owner: "host-helper"`) carrying final tests and fixtures against the reproducible pre-fix implementation or minimal stubs for missing interfaces. Preserve compatible wiring. If reproduction is no longer meaningful, report the affected behavior and resolve the contract instead of inventing a failure.
2. Run all changed-behavior expected IDs there to confirm every ID compiles and fails observably at its expected contract assertion (Red), and confirm the exact same IDs pass on `HEAD` (Green). Check retained behavior for continued success, never require it to fail.
3. Persist per-ID Red→Green replay evidence, update `mergeState.lastRedInputTree` & `lastRedInputPaths` via `patch`, and mark helper `disposition: "replay-evidence-saved"` via `upsert-replay` for `/t3-task-cleanup`.

---

## Section E — Step 5.3–5.4 Rebase Remapping & PR-Diff Coverage Fallback

1. **After ANY rebase rewriting history**:
   - Verify and `patch` remapped ancestor SHAs: `taskMeta.planCommitSha`, (if TDD) `mergeState.contractSha`, and `postRedHead`/`postBlueHead` + `postRedHeadStatus`/`postBlueHeadStatus: "remapped"` (or `"invalidated"` if equivalence unproved so `/t3-task-cleanup` retains temp branches).
   - If TDD, run `compute-red-tree` (run Section D replay if changed).
   - Run focused verification on rebased `HEAD` (full verification runs once upon CR convergence via `/t3-cr-loop` Step 8), refresh `record-calibration` (`check-stage-ready --for stage3` → `READY=1`), and patch `stage: "stage3-cr-pr"`.
2. **Exact PR-diff coverage fallback** (when `PR_TARGET_TIP` is not ancestor of `LAST_REVIEWED_HEAD` OR `REVIEWED_BASE_SHA != PR_MB`):
   - Rebase onto `PR_TARGET_TIP`, apply (1) remapping, re-run `/t3-cr-loop` directly against `PR_TARGET_TIP` (updating `REVIEWED_BASE_SHA == PR_MB` & `LAST_REVIEWED_HEAD`), run TDD `compute-red-tree`/replay if needed, reuse `/t3-cr-loop` Step 8 full verification evidence on that exact SHA (or fill missing checks), and refresh `record-calibration` (`READY=1`) before pushing.
3. **Existing PR base mismatch / `gh` fallback**:
   - Push via `git push -u origin "${VERIFIED_SHA}:refs/heads/${TASK_BRANCH}"`. A task with the visual gate uses `t3-visual-gate.py push` instead (`visual-gate.md`, section 6).
   - New PR: use `pull_request_create` under verified exclusive host checkout where local/upstream/remote refs all equal `VERIFIED_SHA`; else `gh pr create --base <TARGET_BRANCH> --head <TASK_BRANCH>`.
   - Existing PR: native `pull_request_update` cannot change `base`; if `base != <TARGET_BRANCH>`, fix via `gh pr edit <number> --base <TARGET_BRANCH>` (or pause & notify coordinator), then update title/body and verify `base` + `head == VERIFIED_SHA`.
