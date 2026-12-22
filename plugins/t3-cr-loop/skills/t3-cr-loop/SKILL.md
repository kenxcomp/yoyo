---
name: t3-cr-loop
description: Run a T3 Code-native multi-model code review convergence loop (council on Round 1 and step-back via parallel delegate_task, default single model on incremental and confirmation rounds) until verified convergence under the recorded review policy, then stop without pushing, opening a PR, or merging.
---

# T3 CR Loop (Review Only — Local Convergence)

Resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path and read `<PLUGIN_ROOT>/references/review-protocol.md` (authoritative Steps 0, 2–7, shared Step 8 Final Full Verification Gate, and Step 9). **NEVER** substitute `create_threads` or `t3_thread_launch` for `delegate_task`, and NEVER pass `runtimeMode: "approval-required"` (omit `runtimeMode`); under ACP fallback (`T3_ACP_MCP_NODE`), dispatch `delegate_task` via `scripts/t3-delegate-dispatch.sh` and other tools via `acp-mcp-call`, else STOP.

## Procedure

1. **Step 0 — Capabilities & Configuration**: run protocol Step 0.
2. **Step 1 — Preflight**:
   - Resolve `BASE` locally (no network):
     ```bash
     DEFAULT_BRANCH=$(git symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null | sed 's#^origin/##')
     [ -z "$DEFAULT_BRANCH" ] && { git rev-parse --verify --quiet refs/remotes/origin/main >/dev/null && DEFAULT_BRANCH=main || { git rev-parse --verify --quiet refs/remotes/origin/master >/dev/null && DEFAULT_BRANCH=master || DEFAULT_BRANCH=main; }; }
     BASE="${EXPLICIT_BASE:-origin/$DEFAULT_BRANCH}"
     ```
   - If `BASE` is `<remote>/<branch>`, `git fetch <remote> <branch> --quiet` (abort on error).
   - Check `bash "$T3_STATE" tree-clean` (`TREE=clean`), record `START=$(git rev-parse HEAD)` and `FEATURE_BRANCH=$(git branch --show-current)` (abort on detached HEAD), verify `git rev-parse --verify "$BASE"`.
   - **Base-currency gate** (`CR_LOOP_REQUIRE_REBASED=1`, `0` to skip): require `git merge-base --is-ancestor "$BASE" HEAD`; if stale, request decision (orchestrated: escalate via `decision.required` in English; standalone: ask user directly) between **(A) Rebase first** (`git rebase "$BASE"`, stop — never auto-rebase) or **(B) Abort**.
3. **Steps 2–7 — Review Loop**: run protocol Steps 2–7 with `BASE` (on Step `4c` / `4r` escalations, lead with 1–2 plain business sentences on real trigger, worst user-visible impact & trade-offs before listing `Cn` and `file:line` — in English for coordinator/dispatcher handoffs, or the user's language in direct standalone mode).
4. **Step 8 — Final Full Verification Gate & Stop** (after convergence):
   - Run protocol **Step 8 Final Full Verification Gate** (`verify-final-gate` + full task-scope verification; on code fix return to Step 3; on non-code failure stop with `final-verification-failed`).
   - **No remote interaction, no checkout, no merge.** Once Step 8 passes (`FINAL_GATE_OK=1`), delete stale untracked `.cr-loop-handoff-round-*.md` at repo root and keep worktree & ledger.
5. **Step 9 — Report / Handoff**: protocol Step 9 lines plus `Worktree: preserved at <pwd>` and next-step hints (`git push`, `t3-cr-loop-pr`, `t3-cr-loop-merge`).
