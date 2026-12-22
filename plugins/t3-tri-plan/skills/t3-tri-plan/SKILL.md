---
name: t3-tri-plan
description: "Run the T3 Code-native triple-blind Trellis planning pipeline: parallel read-only multi-model design (3 blind candidates), zero-history anonymous blind judge locking winner + surgical cherry-picks + initial design before reveal, risk-based independent design review, execution plan validation, and safe Phase 6 activation."
---

# T3 Tri-Plan (Triple-Blind Trellis Planning Pipeline)

PRD → **3 Blind Read-Only Designers** (parallel `delegate_task`) → **Zero-History Anonymous Blind Judge** (locks Primary Winner + Surgical Cherry-Picks + `initial-design.md` BEFORE attribution reveal) → **Design review** (strict by default, with `routine-locked` available only for new routine plans per the protocol) → `implement.md` & non-seed JSONLs → Safe Phase 6 activation.

Works across **any repository with Trellis** without modifying the repository's existing `/trellis:dual-plan`, `workflow.md`, or `continue.md`.

## Authoritative Protocol (Read First)

Resolve `PLUGIN_ROOT` by following this `SKILL.md`'s real path (`../../` from `skills/t3-tri-plan/SKILL.md`), then **read `<PLUGIN_ROOT>/references/plan-protocol.md` in full** before taking action:

```bash
PLUGIN_ROOT=$(cd -- "$(dirname "$(readlink -f -- "<skill-dir>/SKILL.md" 2>/dev/null || perl -MCwd=abs_path -e 'print abs_path(shift)' -- "<skill-dir>/SKILL.md")")/../.." && pwd -P)
TRI_STATE="$PLUGIN_ROOT/scripts/t3-tri-plan-state.sh"
TRI_DISPATCH="$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh"
```

Before each new design, judging or review batch, refresh models per protocol §3. Resume prepared slots with their original assignments.
For new blind batches use the parent-only `scripts/blind-role.pl` after claiming each slot. Keep line one intact. Give the judge no history and preserve the exact raw reply. See protocol §4 for v3 split-payload / v2 freeze, targeted format-error retry, pending forks and legacy replay.

## Entry Arguments & Overrides

- **No args**: inspect current Trellis task, run `check-freshness`, and resume from the earliest invalid/incomplete stage (including recovering open async runs or Phase 6 activation).
- **Requirement text**: append to matching active task, or create a new Trellis task per `.trellis/workflow.md` **Authorization and Completion**.
- **`<0-6>`**: execute the specified phase (delivering that phase cleanly if single-phase was requested).
- **Per-invocation model/effort overrides** (natural language or `key=value`):
  - `designers=<spec1>,<spec2>,<spec3>` (replaces Phase 1 blind designers; normal run requires 3 distinct `provider/model`)
  - `judge=<spec>` (overrides Phase 2a blind judge ONLY)
  - `model=<spec>` (overrides Phase 3 default reviewer ONLY; never changes `judge`)
  - `council=<spec1>,<spec2>,...` (replaces Phase 3 council reviewers ONLY)
  - `single=<spec>` (forces Phase 3 single reviewer ONLY; conflicts with `model=`/`council=`; never changes Phase 1 `designers` or Phase 2a `judge`)
  - `effort=<val>` (fallback effort; inline `:effort` in any `<spec>` wins)
  - `reconfigure` (re-runs interactive setup wizard for `~/.config/t3-tri-plan/config.json`)

## Critical Compatibility & Safety Rules

1. **`/t3-tri-plan` is the sole resume/re-plan entrypoint for tri-plan tasks.** Native Trellis implementation/check/finish-work entrypoints may take over ONLY after Phase 6 reaches `activated` and `check-freshness` passes (or consume `ready` as a read-only planning deliverable).
2. **Legacy `dual-plan` tasks**: `inspect-task` detects `LEGACY_DUAL_PLAN`. By default keep them on `/trellis:dual-plan`; only migrate on explicit user confirmation (`migrate-legacy --confirm`), which preserves legacy files and never auto-trusts short hashes or mismatched `user_decision` digests.
3. **Never hand-edit `planning-state.json`, `active-run.json`, or `review-ledger.md`.** Always drive state transitions through `t3-tri-plan-state.sh` so `flock`, `.pending.tx.json`, `StrictJson.pm`, `worktree_fp` v3, and `review_baseline_sha256` stay intact.
4. **Never poll `delegate_task`, never substitute `create_threads`/`t3_thread_launch`, and NEVER pass `runtimeMode: "approval-required"`** (omit `runtimeMode` to inherit parent mode; read-only safety is enforced by prompt + `worktree_fp`). If `delegate_task` is absent from native tools and `T3_ACP_MCP_NODE` is set, ALWAYS dispatch via `bash "$TRI_DISPATCH"` (validates allowed fields `task`, `target`, `title`, `role`, `isolation`, `mode`, `clientRequestId` and refuses `approval-required`), else STOP. After dispatching async children (`claim-slot` → `delegate_task` → `record-dispatch`), end your turn with verbatim child thread `link`s and wait for T3 Code wakeups.
5. **English-only inter-agent communication & artifacts**: author all planning artifacts (`prd.md`, `design.md`, `implement.md`, `synthesis.md`, `review-ledger.md`, candidate proposals, blind judge payloads, design review JSON, `product_decisions`, disposition notes, and coordinator/dispatcher escalations) strictly in **English**. Under orchestrated mode (`t3-branch-coordinator` / `t3-branch-dispatcher`), only `t3-branch-coordinator` communicates with the human user — escalate forks/stops to the coordinator/dispatcher in English; only direct standalone user invocations converse in the user's language.
