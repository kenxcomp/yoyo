<div align="center">

# T3 CR Loop

**Multi-model code review that converges, then stops, merges or opens a PR, natively in T3 Code.**

[![Version](https://img.shields.io/badge/version-1.4.5-c9ff5c?style=flat-square)](.codex-plugin/plugin.json)
[![Skills](https://img.shields.io/badge/skills-3-8f82ff?style=flat-square)](#three-independent-skills)
[![T3 Code](https://img.shields.io/badge/T3_Code-native-16171d?style=flat-square)](#quick-start--installation)
[![Multi-Model Council](https://img.shields.io/badge/review-Multi--Model_Council-ffd27a?style=flat-square)](#multi-model-council-tiers--convergence)
[![License](https://img.shields.io/badge/license-MIT-a5a7b2?style=flat-square)](.codex-plugin/plugin.json)

**English** · [简体中文](README_CN.md)

[Skills](#three-independent-skills) · [Quick start](#quick-start--installation) · [Council & tiers](#multi-model-council-tiers--convergence) · [Guardrails](#security-boundaries-gates--guardrails) · [Shared-checkout pilot](#shared-checkout-review-pilot) · [Tests](#verification--tests) · [Protocol](references/review-protocol.md)

</div>

![T3 CR Loop routing map. Host discovery, the scope brief and the risk tier set up review state. Council rounds (initial-full, step-back) and single-reviewer rounds (incremental, confirmation-full) feed the Step 4 decision gates (4h rule gate, 4d scope adjudication, 4r known risk, 4c circuit breakers) and a fix-and-test loop. A converged HEAD passes the shared Step 8 Final Full Verification Gate once, then exits through t3-cr-loop, t3-cr-loop-merge or t3-cr-loop-pr.](docs/images/t3-cr-loop-routing-en.svg)

T3 Code-native multi-model code review convergence loops, forked from `codex-cr-loop` v1.8.1 to avoid conflicts and take full advantage of T3 Code's cross-provider orchestration (`orchestrator_capabilities`, parallel `delegate_task`, native `pull_request_*` tools, and interactive prompts). All three skills share one authoritative [review protocol](references/review-protocol.md); each skill owns only its preflight, its mode-specific Step 8 actions and its report lines.

## Three Independent Skills

| Skill | After Convergence |
|---|---|
| `t3-cr-loop` | **Stops locally.** No push, no PR, no merge. |
| `t3-cr-loop-merge` | **Merges** into the local default branch (`CR_MERGE_TARGET`). Worktree-aware, never pushes. |
| `t3-cr-loop-pr` | **Auto-rebases** onto the latest PR target (default ON) + 1 `full` confirmation round, pushes with explicit reviewed SHA refspec (and pre-rebase pinned `--force-with-lease` if updating an existing PR), and opens/updates the PR via T3 Code `pull_request_*` tools (`gh` fallback). |

Every mode runs the same shared Step 8 [Final Full Verification Gate](references/review-protocol.md#step-8-shared--final-full-verification-gate-single-authoritative-definition) on the converged `HEAD` before it stops, merges or pushes. For a task with the [visual fidelity gate](../t3-workflow/references/visual-gate.md) of T3 Workflow, it also needs a fresh visual PASS or an approved waiver for that commit.

## Quick Start & Installation

### Option 1: Install skills into `~/.agents/skills/` (recommended for local checkout)

```bash
bash plugins/t3-cr-loop/scripts/install-skills.sh
bash plugins/t3-cr-loop/scripts/install-skills.sh --check
```

Then run **"Restart agent session"** in T3 Code so the three skills (`t3-cr-loop`, `t3-cr-loop-merge`, `t3-cr-loop-pr`) register in the `/` and `$` menus. Use `--project /path/to/repo` for project-local installation or `--uninstall` to remove symlinks.

### Option 2: Add via `.agents/plugins/marketplace.json`

Add this repository (`git@github.com:kenxcomp/yoyo.git`, ref `main`) as a plugin marketplace with sparse paths `.agents/plugins` and `plugins/t3-cr-loop`.

### First run

```text
Run t3-cr-loop on this branch.
Run t3-cr-loop-merge into local main.
Run t3-cr-loop-pr and open a PR.
```

Per-invocation overrides:

```text
Run t3-cr-loop model=claudeAgent/claude-opus-5-6 effort=xhigh
Run t3-cr-loop council=antigravity/gemini-4-neon:xhigh,claudeAgent/claude-opus-5-6:max,codex/gpt-6.2-sol:high
Run t3-cr-loop single=codex/gpt-6.2-sol:high
Run t3-cr-loop reconfigure
```

Unavailable models or invalid effort values fail explicitly — the loop never silently swaps providers/models.

## Multi-Model Council, Tiers & Convergence

With [T3 Workflow](../t3-workflow/README.md#local-model-settings) installed, open `/t3-model-settings` and select **Code review**. Choose a group of models for the first review and a single reviewer for follow-ups. Save before the next review round. First-run setup and provider authorization still apply.

| Round purpose | Reviewers |
|---|---|
| `initial-full` (Round 1), `step-back` | Parallel multi-model **council** via `delegate_task` |
| `incremental`, `confirmation-full`, `post-rebase-confirmation` | **Default single reviewer** |

1. **Dynamic host discovery**: calls T3 Code `orchestrator_capabilities` (with `search` when `omittedModels > 0`) to inspect enabled providers (`canRunChildTask == true`), exact model IDs, and each provider's real effort option key (`thought_level` for Antigravity, `effort` for Claude, `reasoningEffort` for Codex).
2. **First-run onboarding** (when `~/.config/t3-cr-loop/config.json` does not exist, or when `reconfigure` is passed):
   - Choose a **default single reviewer** + effort (used on `incremental`, 2nd-round `confirmation-full`, and PR 8.0 `post-rebase-confirmation` rounds; pre-recommends `codex/gpt-6.2-sol` at `reasoningEffort: "medium"`).
   - Multi-select **council reviewers** for `initial-full` (Round 1) and `step-back` rounds (pre-recommends the available models from the [onboarding defaults](references/edge-cases.md), one each from Antigravity, Claude and Codex, at high effort).
   - Choose **unified effort** (strict intersection of allowed values across selected models, never silently clamped) or **per-model effort**.
   - Persists only user-confirmed settings to `~/.config/t3-cr-loop/config.json` (overridable by `T3_CR_LOOP_CONFIG`, repo `.t3-cr-loop.json`, and per-invocation args).
3. **Per-invocation overrides**: see [First run](#first-run).

### Risk tiers

Select a tier with `CR_LOOP_TIER=high-risk|standard|ui-light`, `init --tier`, or `knobs.tier`. Explicit `CR_LOOP_ROUND_CAP`/`CR_LOOP_MAX_ROUNDS`/`CR_LOOP_MAX_CYCLES` still override.

| Tier | Typical use | `ROUND_CAP` | `MAX_ROUNDS` | `RISK_PROMPT_ROUND` |
|---|---|---|---|---|
| `high-risk` | Default strict limits | 3 | 8 | 2 |
| `standard` | Everyday product features | 2 | 6 | 2 |
| `ui-light` | Light UI changes | 2 | 4 | 2 |

In `ui-light`, findings about tests alone are always P3. If a reviewer still reports one as P2 and marks it `[test-only:<kind>]`, `finish` lowers it to P3 when its fixed conditions hold, never in a round with a reported P0 or P1. The ledger and report show both severities. See mechanism 8 under [Guardrails](#security-boundaries-gates--guardrails) for the conditions.

### Review scope and convergence

New routine coordinator tasks may select `init --routine --tier standard` (or `ui-light`) before the first round. The state machine records actual rounds. It can close after a complete clean initial council or an independently verified local fix with focused evidence. All final checks still apply. Existing tasks, standalone defaults and high-risk work retain the strict policy. See [the review protocol](references/review-protocol.md#step-2--state-setup).

For confirmed medium/high defects outside the current change, including additional sites of the same root, ask the user whether to create a separate card. Group duplicate roots and keep the current fix bounded. Autonomous scope rulings never authorize creating a card.

## Security Boundaries, Gates & Guardrails

Child review delegates run with `role: "review"`, `mode: "async"`, and `isolation: "shared"`. Unlike CLI `codex exec --sandbox read-only -c project_doc_max_bytes=0`, T3 `delegate_task` does not provide OS-level read-only sandboxing or suppress provider startup loading of working-tree `AGENTS.md`/`CLAUDE.md`. `t3-cr-loop` instead enforces:

| # | Guardrail | What it enforces | Entry point |
|---|---|---|---|
| 1 | Base-pinned rules | Rules come from the base commit; working-tree rules are untrusted content | `git show <BASE_SHA>:<path>` |
| 2 | Rule gate (`4h`) | Removed/rewritten/deleted/binary/symlink/gitlink rule edits block with `VERDICT=needs-human` | `scripts/review-rules.sh`, `ack-rules` |
| 3 | Strict JSON + `tree_fp` | Fail-closed child responses and start/finish drift checks | `scripts/parse-review.pl` |
| 4 | Provider authorization | Unauthorized `providerInstanceId` needs approval before receiving repo context | `.t3-cr-loop.json` |
| 5 | Known-risk gate (`4r`) | Low-ROI edge cases accepted only when `P0=0 && P1=0` | `t3-cr-state.sh accept-risk` |
| 6 | Anti-loop breakers (`4c`) | Class reopen, round and cycle caps; health diagnosis | `t3-cr-state.sh diagnose` |
| 7 | Tiered testing + Step 8 gate | Focused tests mid-loop, full task-scope verification once at the end | `t3-cr-state.sh verify-final-gate` |
| 8 | Severity calibration | P0/P1 dual-bar rubric, policy boundaries, late-round P1 appeal, tier presets | `t3-cr-state.sh downgrade-p1` |
| 9 | Scope & proportionality (`4d`) | Scope brief injection, diff-bloat warning, any-round scope adjudication | `adjudicate-scope`, `set-scope-brief` |

<details>
<summary><strong>Full details of all nine mechanisms</strong></summary>

1. Base-pinned rules (`git show <BASE_SHA>:<path>`) in the prompt, treating working-tree rules as untrusted content.
2. Deterministic host rule inspection (`scripts/review-rules.sh`, raw git modes & blobs, immune to `.gitattributes` and `diff.relative=true`) blocking removed/rewritten/deleted/binary/symlink/gitlink rule edits with `VERDICT=needs-human` until explicitly approved via `ack-rules`.
3. JSON-only child responses validated fail-closed (`scripts/parse-review.pl`), plus start/finish `tree_fp` (v2) drift checks covering tracked diffs and non-ignored, non-handoff untracked files (gitignored files, edited-and-reverted files, git metadata, and startup-loaded instructions are outside `tree_fp`'s visibility).
4. Project `.t3-cr-loop.json` provider authorization: any `providerInstanceId` not in the user's `authorizedProviders` requires explicit user approval before sending repo context.
5. Low-ROI edge-case known-risk gate (`4r` / `t3-cr-state.sh accept-risk`, v1.1.0): strictly gated to rounds with `P0=0 && P1=0 && RISK_ACCEPTABLE=1`. In manual mode, the user confirms the trade-off after seeing the trigger, impact and cost of a fix. Rule changes require separate approval. In [autonomous mode](../t3-workflow/skills/t3-autonomous-mode/SKILL.md), the agent can make and record these decisions. Accepting all findings on a `full`/`step-back` round converges immediately (`0` extra review rounds); on an `incremental` round, records `accepted-risk` in the ledger and runs `1` `confirmation-full` round. All accepted risks are transparently recorded in the final report and PR body.
6. Anti-loop convergence guards (v1.2.0):
   - **Convergence-only `confirmation-full` scope + `RISK_PROMPT_MANDATORY=1` escalation**: confirmation and post-rebase confirmation rounds verify zero P0/P1, zero regressions, and zero reopened classes without hunting for brand-new low-ROI P2 nitpicks; whenever `P0=0 && P1=0 && P2>0` on `confirmation-full` / `post-rebase-confirmation` (new or reopened P2) or at `rounds_in_cycle >= RISK_PROMPT_ROUND` (`2`), `finish` (and `next` on untouched `HEAD`) emits `RISK_PROMPT_MANDATORY=1` to route immediately into Step `4r`.
   - **Per-class reopen circuit breaker (`CR_LOOP_MAX_CLASS_REOPENS=2`)**: any class reopened `>= 2` times since the last `step-back` immediately escalates to structural `step-back` (forbidding per-callsite `guard` patches) or stops with `STOP_REASON=class-reopen-exhausted`.
   - **Hard total-round budget per cycle (`CR_LOOP_MAX_ROUNDS=8`) + branch-level cross-cycle hard cap (`CR_LOOP_MAX_CYCLES=2`) + `diagnose`**: caps runaway cycles (`STOP_REASON=max-rounds-reached` / `STOP_REASON=max-cycles-reached`, preserving branch cycle history across plain `reset` unless explicitly cleared via human-only `reset --ack-split-or-redesign --reason "..."`), outputs a root-cause health table via `t3-cr-state.sh diagnose`, and forbids inertial "+1 step-back" or 3rd-cycle restart recommendations at Step `4c`.
7. Tiered testing policy, script-enforced Step 8 gate & hot/cold reference split (v1.3.0):
   - **Intermediate routine fix rounds (`5b`)**: run only minimal focused tests directly affected by that round's diff (single primary dev platform when shared logic does not touch platform-specific files), requiring green pass before committing; skip full task suites, cross-platform simulators, full builds, and repo-wide lint during intermediate rounds.
   - **Structural `step-back` rounds (`4s`)**: run module-boundary affected tests for the affected layer and Step `5c` regression protection, requiring green pass before committing.
   - **Post-convergence Final Full Verification Gate (Step 8, enforced by `t3-cr-state.sh verify-final-gate`)**: verifies clean working tree, pinned `HEAD == LAST_REVIEWED_HEAD`, recorded convergence (`CONVERGENCE_RECORDED=1`, incl. `POST_REBASE_CONFIRMED=1`), and range-scoped `git diff --check "$BASE_SHA...$HEAD"`, then runs full task-scope verification (complete suites + cross-platform tests/builds + lint) **once** on the final converged `LAST_REVIEWED_HEAD`; any code fix advances `HEAD` and MUST return to Step 3 to re-converge. The check before the gate uses `--allow-superseded-run`: a managed run of an older commit is reported, and the unlock ends it. All other checks block on any active run.
   - **Hot-path / cold-path split**: main `review-protocol.md` and `SKILL.md` files carry the lean hot path (~60% smaller default prompt context), while rare/recovery branches (`4h`, `4r`, `4c`, `5a`, crash recovery, council merge, PR rebase/force-push/`gh` fallback) live in on-demand `references/edge-cases.md` and `references/pr-fallback-and-recovery.md`.
8. Pragmatic severity calibration, upgraded `4r` & PR risk-tier presets (v1.4.0):
   - **Strict positive P0/P1 dual-bar rubric with default-downgrade** (`write_prompt` `WHAT TO REPORT`): requires every `P1` to satisfy BOTH (a) reproducible on a normal user/API path without narrow timing interleaving or contrived host setups AND (b) material functional failure, broken contract, or wrong persistent state — defaulting anything failing either bar to `P2`/`P3` (e.g. narrow races, fail-closed zero-wrong-write retryable edge cases, platform/OS API limits, non-breaking UX/copy imprecision).
   - **Class-scope policy boundary exemption** (`accept-risk --scope-boundary "<policy>"`): records an explicit `[policy-boundary: ...]` in `ledger.md` and instructs reviewers not to reopen an accepted class for another sub-rule combination that remains inside that zero-bad-write policy boundary.
   - **Late-round P1 downgrade appeal** (`t3-cr-state.sh downgrade-p1`, strictly `P0=0 && rounds_in_cycle >= 3`, fingerprint/HEAD/base/tree/reflog-bound, explicit user confirmation only): reclassifies user-confirmed over-graded P1s to P2 in `ledger.md` and transitions directly into Step `4r` (`RISK_ACCEPTABLE=1` + fresh `RISK_FP=`), also surfaced by read-only `diagnose` for Step `4c`.
   - **PR risk-tier presets** (`CR_LOOP_TIER=high-risk|standard|ui-light`, `init --tier`, or `knobs.tier`): `high-risk` keeps `ROUND_CAP=3, MAX_ROUNDS=8, RISK_PROMPT_ROUND=2`; `standard` (everyday product features) sets `ROUND_CAP=2, MAX_ROUNDS=6, RISK_PROMPT_ROUND=2`; `ui-light` sets `ROUND_CAP=2, MAX_ROUNDS=4, RISK_PROMPT_ROUND=2` (`RISK_PROMPT_MANDATORY=1` aggregates remaining P2s early into Step `4r` from Round 2 — and on `confirmation-full` / `post-rebase-confirmation` — while keeping `confirmation-full` mandatory after incremental `accept-risk`), while explicit `CR_LOOP_ROUND_CAP`/`CR_LOOP_MAX_ROUNDS`/`CR_LOOP_MAX_CYCLES` still override.
   - **Findings about tests alone** (no production defect): always P3 in `ui-light`. In `standard` and `high-risk` they are P3 too, or P2 if they name a core business or data-safety behavior that the tests leave unverified. A test that damages real data or an external system is judged by that damage in every tier. In `ui-light`, `finish` also lowers a P2 to P3 itself if the reviewer marked it `[test-only:<kind>]`, every location is a tracked test file, no other file is named and no field hits a fixed list of contradictions. It trusts the marker and does not judge sentences, so a marked product fault in other words is lowered too. Without the marker only a few fixed statements qualify. It never does so in a round with a reported P0 or P1. `RECLASSIFIED=[...]`, the ledger and the report show both severities.
9. Anti-over-engineering & review boundary guardrails:
   - **First-class review boundary injection** (`init/prepare --scope-brief|--scope-brief-file`, `set-scope-brief`): persists branch scope, non-goals, and threat model in `$STATE_DIR/scope-brief.md` and injects them (plus user-confirmed `$STATE_DIR/scope-whitelist.md` boundaries) near the top of every round's `prompt.md`, requiring out-of-boundary suggestions to stay in `out_of_scope[]`.
   - **Proportionality red line & diff-bloat warning**: instructs reviewers not to demand heavy parsers, custom locking, or speculative adversarial hardening when complexity outweighs real benefit, and emits advisory `BASELINE_DIFF_LINES`/`CURRENT_DIFF_LINES`/`DIFF_BLOAT_RATIO`/`DIFF_BLOAT_WARNING` metrics at `finish` when incremental fix diffs bloat (`>= 1.5x` and `+200` lines vs Round 1).
   - **Any-round scope/severity dispute adjudication gate** (`adjudicate-scope (--user-confirmed | --autonomous-session <SESSION_ID>)`, or `--standing-decision` under a user's [standing rule](../t3-workflow/references/standing-rules.md)): lets the host escalate out-of-scope or disproportionate blocking findings at any round (single-reviewer or council, `P0`/`P1`/`P2`) for explicit `out-of-scope` (writes `scope-whitelist.md` + `scope-excluded` ledger audit), `downgrade-to-risk`, or `must-fix` ruling — fail-closed without `--user-confirmed` in manual mode, and transparently audited as high-risk (`cr-4d-scope-adjudication`) with full `availableOptions[]` in opt-in `/t3-autonomous-mode`.

</details>

## Shared-Checkout Review Pilot

The [dispatch protocol](references/review-protocol.md#3b-prepare--dispatch-parallel-delegate_task-reviewers) supports an opt-in short task for native reviewers sharing a trusted local plugin and checkout. The existing Bash, Perl and Git installation suffices. Inline prompts remain available for older or non-shared installations. ACP still sends the prepared file directly.

```bash
# After prepare and claim-slot, send stdout as the native task.
perl "$PLUGIN_ROOT/scripts/t3-cr-context.pl" card "$ROUND_DIR" "$PARENT_THREAD_ID" "$CLIENT_REQUEST_ID"
# Before leaving the checkout, render only this run's consecutive review rounds.
perl "$PLUGIN_ROOT/scripts/t3-cr-report.pl" "$PARENT_THREAD_ID" "${ROUND_DIRS[@]}"
perl "$PLUGIN_ROOT/scripts/t3-cr-report.pl" --index "$PARENT_THREAD_ID" "${ROUND_DIRS[@]}"
```

> [!NOTE]
> **Existing path limitation.** A Chinese path in the Git common directory reproduced a missing result file at `finish`, including with inline dispatch. Treat it as a reviewer error. A linked worktree with Chinese characters and an ASCII common directory passed the standalone tests.

<details>
<summary><strong>How the card reader and report index work</strong></summary>

The reviewer runs the card's `read` command. Incremental reviews preserve class IDs, patterns, instances, prevention, notes and the latest fixes. Earlier proposed fixes and pre-existing issues are available via `expand`. Full reviews retain the complete finding history. The reader removes partial approval text and absent provider details from both views. It uses the original round records to distinguish proposed fixes from author notes. Keep those records available throughout the run. A mismatch requires [recovery](references/edge-cases.md#review-references).

The Markdown table hashes the exact canonical index bytes including the trailing newline. The index checks recorded slot digests and transaction copies, revalidates merged counts and fingerprints the current archived files for comparison. Store the digest with the task receipt. It cannot authenticate edits made before collection or replace the original council decision. The report marks a verdict as historical when a later round starts, HEAD changes, or the recorded base ref moves or disappears. Record risk decisions, actual tests, gate outcomes and delivery evidence separately. Both tools write only to stdout, leaving evidence in the existing branch state until manual cleanup.

</details>

## Verification & Tests

Run the regression suites from the repository root:

```bash
bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh
bash plugins/t3-cr-loop/scripts/test-t3-cr-context.sh
```

Core scripts: `scripts/t3-cr-state.sh` (state machine and gates), `scripts/review-rules.sh` (rule inspection), `scripts/parse-review.pl` (strict JSON validation), `scripts/t3-cr-context.pl` and `scripts/t3-cr-report.pl` (shared-checkout pilot).

## Related Plugins

- [T3 Workflow](../t3-workflow/README.md) — model settings panel, branch coordination, Red/Blue TDD and autonomous mode.
- [T3 Tri-Plan](../t3-tri-plan/README.md) — independent proposals, blind judging and design review.
- [Yoyo for T3 Code](../../README.md) — installation of all three plugins and the full workflow guide.

**License** · MIT
