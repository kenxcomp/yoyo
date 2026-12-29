<div align="center">

# T3 Tri-Plan

**Triple-blind Trellis planning and design-review convergence for T3 Code**

*Three models design blind. An anonymous judge decides before anyone learns who wrote what.*

[![Version](https://img.shields.io/badge/version-1.1.0-c9ff5c?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)
[![Skills](https://img.shields.io/badge/skills-1-8f82ff?style=flat-square&labelColor=16171d)](skills/t3-tri-plan/SKILL.md)
[![T3 Code](https://img.shields.io/badge/T3_Code-native-f3f3ef?style=flat-square&labelColor=16171d)](#required-host-tools)
[![Trellis](https://img.shields.io/badge/Trellis-compatible-ffd27a?style=flat-square&labelColor=16171d)](#compatibility-with-native-trellis-entrypoints)
[![License](https://img.shields.io/badge/license-MIT-a5a7b2?style=flat-square&labelColor=16171d)](.codex-plugin/plugin.json)

**English** · [简体中文](README_CN.md)

[Why Tri-Plan](#why-tri-plan) · [Quick start](#quick-start) · [Pipeline](#seven-phase-pipeline) · [Configuration](#configuration-and-overrides) · [Safety](#safety-integrity-and-trellis-compatibility) · [Tests](#verification-and-tests)

</div>

![T3 Tri-Plan routing map: Step 0 host preflight and Phase 0 PRD, three blind designers, an anonymous judge that locks before reveal, routine or strict design review with Phase 4 revision, then Phase 5 plan validation and Phase 6 process-locked activation.](docs/images/t3-tri-plan-routing-en.svg)

T3 Tri-Plan is a standalone plugin with one skill, `/t3-tri-plan`. It works in any repository with `.trellis/` and never modifies the repository-local `/trellis:dual-plan`, `workflow.md` or `continue.md`.

## Why Tri-Plan

### Guiding principle

> 一个好的设计流程，应该能够判断哪些风险必须在编码前消除，哪些风险只有进入实现、运行测试以后才能真正消除。

Design review should distinguish risks that must be resolved before coding from those that only implementation and testing can resolve. For example, decide who may commit a result during design. Test what happens when two writers race or a process crashes during the commit.

### Highlights

| | Capability | What it guarantees |
| --- | --- | --- |
| 🎭 | **True triple-blind parallel design** (Phase 1) | Three independent read-only designers with zero parent history and zero disk writes. Their replies become shuffled anonymous slot files. |
| ⚖️ | **Anonymous blind judging and pre-reveal freeze** (Phase 2) | A fresh zero-history judge picks one primary winner plus surgical cherry-picks backed by `CONFIRMED` `file:line` checks. The decision and initial design lock **before** attribution is revealed. |
| 🔁 | **Risk-based design review** (Phases 3–4) | Routine tasks can skip review rounds. Strict review uses a council on structural rounds and one reviewer on follow-ups, with round budgets, baseline drift checks and stall detection. |
| 🔒 | **Atomic transactions and safe activation** (Phases 5–6) | `flock` transactions, replayable `.pending.tx.json`, non-seed manifest validation and a process-lifetime `.activation.lock` around Trellis activation. |

<details>
<summary><b>Highlight details</b></summary>

1. **True triple-blind parallel design (Phase 1)**
   - Dispatches 3 independent read-only `delegate_task` designers in parallel (pre-recommending the models from the [protocol defaults](references/plan-protocol.md) that `orchestrator_capabilities` reports as available, one each from Antigravity, Claude and Codex).
   - Zero parent history and zero disk writes by children: plain Markdown is returned in the final reply and validated by the fence-aware `validate-candidate.pl`. Shuffled anonymous slot files (`candidates/candidate-{a,b,c}.md`) are written atomically only after collection.
2. **Zero-history anonymous blind judging and pre-reveal freeze (Phase 2)**
   - A fresh zero-history read-only Blind Judge evaluates the anonymous candidates against real repository code and selects **1 Primary Winner** + **Surgical Cherry-Picks**. Every cherry-pick is backed by a `CONFIRMED` `file:line` fact check belonging to that exact source slot. The judge produces locked `blind-eval.json`, `synthesis-body-locked.md` and `initial-design.md` **before** `reveal-blind-map` unlocks.
   - Phase 2b mechanically verifies that `design.md` is byte-identical to the pre-reveal `initial-design.md` and appends only the `## Attribution Reveal` table to `synthesis.md`.
3. **Risk-based design review (Phases 3–4)**
   - The default and all existing plans keep strict review. For a new routine task, the coordinator can request `commit-phase0 --routine`. Three distinct designers, a recorded judge, canonical assembly and an unchanged baseline allow `next-review` to report `routine-locked` and proceed to Phase 5. This records no review rounds. Use `commit-phase0 --strict` before activation if material risk emerges.
   - Strict review uses a parallel multi-model council on `initial-full` and `step-back` rounds and the default single reviewer on `incremental` and `confirmation-full` rounds.
   - New review histories pause after five committed rounds, or earlier if the first round after a step-back repeats issues without progress. Existing histories retain their original limits. A pause never certifies a design. Use [Phase 4](references/plan-protocol.md) to simplify, split, redesign or move executable checks for settled contracts into the implementation plan. A reasoned extension covers one more round.
   - Fixes `dual-plan`'s `step-back` counter bug (`step_backs_done += 1` AND `dirty_since_step_back = 0` on a committed `step-back`), enforces `disposition-required` before the next review, checks cross-round `review_baseline_sha256` (detecting source code, `REVIEW.md` or spec drift between clean rounds), and enforces strict unique-key JSON validation (`StrictJson.pm`) plus frozen baseline rule anchor verification.
4. **Atomic `flock` transactions and safe Phase 6 activation**
   - Process-exit-safe `flock` + two-phase replayable `.pending.tx.json`, with 3-state Pre/Done/Conflict verification that catches recreated archive sources and symlinks.
   - Independent Phase 5 non-seed JSONL and codification validation, closing `task.py validate`'s missing/seed-only gap.
   - Process-lifetime `.activation.lock`, dual-source fail-closed `after_start` hook probing, zero-exit hook warning detection, and a shared `verify_activation_postconditions` across normal completion, crash recovery and manual resolution.

</details>

## Quick start

### Required host tools

`t3-tri-plan` requires T3 Code's orchestration MCP tools: `orchestrator_capabilities`, `delegate_task`, `task_cancel`, `t3_thread_list` and `t3_thread_read` (plus interactive prompting via `ask_question` when available). The target repository must contain `.trellis/`.

### Installation

`t3-tri-plan` supports two distinct discovery mechanisms:

- **Marketplace plugin discovery**: registered in [`.agents/plugins/marketplace.json`](../../.agents/plugins/marketplace.json).
- **Global or project skill symlinks**: installed by `scripts/install-skills.sh`, which strictly checks symlink ownership and never overwrites or removes user-owned files or links.

```bash
# Install into ~/.agents/skills/ (default) and ~/.claude/skills/
bash plugins/t3-tri-plan/scripts/install-skills.sh
bash plugins/t3-tri-plan/scripts/install-skills.sh --target "$HOME/.claude/skills"

# Verify installation
bash plugins/t3-tri-plan/scripts/install-skills.sh --check
bash plugins/t3-tri-plan/scripts/install-skills.sh --target "$HOME/.claude/skills" --check

# Optional: install into one project or uninstall cleanly
bash plugins/t3-tri-plan/scripts/install-skills.sh --project /path/to/repo
bash plugins/t3-tri-plan/scripts/install-skills.sh --uninstall
```

Restart your T3 Code agent session after installing so the `t3-tri-plan` skill loads. Then try:

> Run t3-tri-plan on the current Trellis task.

## Seven-phase pipeline

| Phase | Name | What happens | Key artifacts |
| --- | --- | --- | --- |
| Step 0 | Host preflight | Trellis preflight, live model discovery via `orchestrator_capabilities`, first-run setup and provider authorization | `~/.config/t3-tri-plan/config.json` |
| 0 | Task & PRD | Create or reuse the Trellis task, write the PRD and choose the review mode (`--strict` by default, `--routine` only when the coordinator selects it) | `prd.md` |
| 1 | Triple-blind design | Three read-only designers work in parallel from the pinned PRD; replies are validated and shuffled into anonymous slots | `candidates/candidate-{a,b,c}.md` |
| 2a | Blind judge | A zero-history judge verifies facts, picks a winner and cherry-picks, and locks its decision before reveal | `blind-eval.json`, `synthesis-body-locked.md`, `initial-design.md` |
| 2b | Reveal & assembly | `reveal-blind-map`, then mechanical assembly; post-reveal tampering is rejected (`POST_REVEAL_TAMPER`) | `design.md`, `research/plans/synthesis.md` |
| 3 | Design review | `next-review` routes `routine-locked`, council or single-reviewer rounds | `review.md`, `review-ledger.md` |
| 4 | Controlled revision | Dispositions, codification of recurring classes, step-back assessment and stop decisions | `design_revisions[]` |
| 5 | Execution plan | Map acceptance to tests, carry every implementation check forward, validate manifests | `implement.md`, `implement.jsonl`, `check.jsonl` |
| 6 | Readiness & activation | Full freshness gate, then process-locked `task.py start` | `planning-state.json` (`activated`) |

### Routine vs strict review

| | `--routine` | `--strict` (default) |
| --- | --- | --- |
| When | Coordinator explicitly selects it at creation for a bounded ordinary task | Risk is unclear, the user or repository requires it, or a material risk involves data integrity, migration, cross-device persistence, concurrency, authorization or entitlements |
| Review | `next-review` reports `routine-locked`; no reviewers are dispatched and no rounds are recorded | Council on `initial-full` and `step-back`; default single reviewer on `incremental` and `confirmation-full` |
| Requires | Three valid distinct designers, a verified judge run without open forks, canonical `commit-phase2b --assemble`, no review activity, unchanged PRD, design, candidates and baseline | Convergence or a recorded user decision |
| Escalation | `commit-phase0 --strict` before activation if material risk emerges (one-way) | Existing strict tasks cannot opt in to routine later |

Manual judge imports, degraded runs and drift fall back to normal review.

### Design decisions and implementation checks

For new reviews, give each finding a severity and a `resolution_stage`:

| `resolution_stage` | Effect |
| --- | --- |
| `design` | Blocks design convergence until its contract is resolved |
| `implementation` | Keeps its severity and creates a mandatory test scenario for an agreed contract |
| `advisory` | Optional |

Reopen reasons distinguish an unresolved issue, a regression, a failure introduced by a revision and new evidence.

The coordinator copies the ledger's generated implementation checks into `implement.md`. Phase 5 checks the exact class ID, severity, invariant, entrypoint, scenario and expected result. Passing this gate confirms that the plan carries the checks forward. Running the tests and collecting evidence remain implementation responsibilities.

Existing review histories and open batches without `review_contract: 2` retain their previous gates. Resume through `/t3-tri-plan` and leave historical state intact.

The full protocol lives in [references/plan-protocol.md](references/plan-protocol.md).

## Configuration and overrides

With [T3 Workflow](../t3-workflow/README.md#local-model-settings) installed, open `/t3-model-settings` and select **Plan & review** to assign the three designers, blind judge, single reviewer and review council. Complete first-run setup and authorize providers in Tri-Plan. Explicit invocation options take precedence over panel choices.

- **User config** (independent from `t3-cr-loop`): `~/.config/t3-tri-plan/config.json` (override the path with `T3_TRI_PLAN_CONFIG`). Guided interactively on first run (`reconfigure` to re-run).
- **Optional repo override**: `<repo-root>/.t3-tri-plan.json`. It cannot set `authorizedProviders`; new providers require explicit user authorization.
- **Per-invocation overrides**:

| Option | Example | Scope |
| --- | --- | --- |
| `designers=` | `designers=antigravity/gemini-4-neon,claudeAgent/claude-opus-5-6,codex/gpt-6.2-sol` | Phase 1 designers |
| `judge=` | `judge=codex/gpt-6.2-sol:high` | Phase 2a judge only; never altered indirectly by `single=` or `model=` |
| `model=` / `effort=` | `model=codex/gpt-6.2-sol` / `effort=high` | Default model and effort |
| `council=` | `council=antigravity/gemini-4-neon:high,claudeAgent/claude-opus-5-6:high,codex/gpt-6.2-sol:high` | Phase 3 council rounds |
| `single=` | `single=codex/gpt-6.2-sol:high` | Phase 3 only; conflicts with `model=` / `council=` |

## Safety, integrity and Trellis compatibility

<details>
<summary><b>Atomic transactions and process-locked activation</b></summary>

- Every state change runs under a process-exit-safe `flock` with a two-phase replayable `.pending.tx.json`. Recovery uses 3-state Pre/Done/Conflict verification that catches recreated archive sources and symlinks.
- Phase 5 independently validates non-seed `implement.jsonl` / `check.jsonl` and codification coverage, closing `task.py validate`'s missing/seed-only gap.
- Phase 6 holds a process-lifetime `.activation.lock`, probes `after_start` hooks from two sources fail-closed, detects hook warnings even on exit 0, and runs the shared `verify_activation_postconditions` predicate for normal completion, crash recovery and manual resolution.

</details>

<details>
<summary><b>Anonymous role inputs and v2/v3 receipts</b></summary>

For new batches the parent uses [blind-role.pl](scripts/blind-role.pl) to build a task from a claimed slot. New judge runs default to the v3 split-payload format (strict JSON metadata + `<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>` + raw Markdown design) while preserving full v2 and legacy v1 replay compatibility. The [receipt protocol](references/blind-receipts.md) describes the deterministic report, exact raw evidence, pre-reveal freeze and legacy replay. No Workflow installation is required.

The judge verifies evidence independently and keeps its twelve-dimension assessment, technical trade-offs and full design. The script renders the report and seals the raw receipt and its digests before attribution is revealed. Earlier batches keep their original protocol and their locked artifacts stay unchanged. Blind review in a shared workspace still relies on the read-only convention and manual verification.

</details>

### Compatibility with native Trellis entrypoints

- ✅ **Safe native handoff**: once `t3-tri-plan` completes Phase 6 (`activated`) and `check-freshness` passes, native Trellis implementation, check and finish-work steps can consume `task.json`, `prd.md`, `design.md`, `implement.md`, `implement.jsonl`, `check.jsonl` and `planning-state.json`.
- ⛔ **Unsafe native resume**: native `/trellis:dual-plan` and `/trellis:continue` freshness reroutes do not understand 3-candidate artifacts, `.tri-plan.lock`, `.pending.tx.json`, `active-run.json`, `review_baseline_sha256`, `design_revisions[]` or `activation_uncertain`. Always use `/t3-tri-plan` to resume or re-plan a tri-plan task.

## Verification and tests

Run from the repository root:

```bash
python3 -B plugins/t3-tri-plan/scripts/test-blind-v2.py
bash plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh
```

Core scripts: [`t3-tri-plan-state.pl`](scripts/t3-tri-plan-state.pl) (state engine), [`blind-role.pl`](scripts/blind-role.pl) (anonymous role tasks) and [`lib/StrictJson.pm`](scripts/lib/StrictJson.pm) (strict unique-key JSON).

## Related plugins

| Plugin | Role |
| --- | --- |
| [T3 Workflow](../t3-workflow/README.md) | Model settings panel, branch coordination, Red/Blue TDD (`/t3-tdd-adversarial`), autonomous mode and workflow reports |
| [T3 CR Loop](../t3-cr-loop/README.md) | Code review rounds with local stop, local merge and PR exits |
| [Yoyo](../../README.md) | Installs all three plugins and shows how a task moves through them |
