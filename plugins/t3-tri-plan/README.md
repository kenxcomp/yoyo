# T3 Tri-Plan

T3 Code-native **triple-blind Trellis planning & design-review convergence pipeline** — standalone plugin usable across any repository with `.trellis/`, without modifying repository-local `/trellis:dual-plan`, `workflow.md`, or `continue.md`.

## Guiding principle

> 一个好的设计流程，应该能够判断哪些风险必须在编码前消除，哪些风险只有进入实现、运行测试以后才能真正消除。

Design review should distinguish risks that must be resolved before coding from those that only implementation and testing can resolve. For example, decide who may commit a result during design. Test what happens when two writers race or a process crashes during the commit.

## Highlights

1. **True Triple-Blind Parallel Design (Phase 1)**:
   - Dispatches 3 independent read-only `delegate_task` designers in parallel (pre-recommending `antigravity/gemini-4-neon`, `claudeAgent/claude-opus-5-5`, and `codex/gpt-6.2-sol` when available via `orchestrator_capabilities`).
   - Zero parent history, zero disk writes by children (plain Markdown returned in final reply, validated by fence-aware `validate-candidate.pl`), shuffled anonymous slot files (`candidates/candidate-{a,b,c}.md`) written atomically only after collection.
2. **Zero-History Anonymous Blind Judging & Pre-Reveal Freeze (Phase 2)**:
   - A fresh zero-history read-only Blind Judge evaluates the anonymous candidates against real repository code, selects **1 Primary Winner** + **Surgical Cherry-Picks** (every cherry-pick backed by a `CONFIRMED` `file:line` fact check belonging to that exact source slot), and produces locked `blind-eval.json`, `synthesis-body-locked.md`, and `initial-design.md` **before** `reveal-blind-map` unlocks.
   - Phase 2b mechanically verifies `design.md` is byte-identical to pre-reveal `initial-design.md` and appends only the `## Attribution Reveal` table to `synthesis.md`.
3. **Risk-based design review (Phases 3–4)**:
   - The default and all existing plans keep strict review. For a new routine task, the coordinator can request `commit-phase0 --routine`. Three distinct designers, a recorded judge, canonical assembly and an unchanged baseline allow `next-review` to report `routine-locked` and proceed to Phase 5. This records no review rounds. Use `commit-phase0 --strict` before activation if material risk emerges.
   - Strict review uses parallel multi-model council on `initial-full` and `step-back` rounds; default single reviewer on `incremental` and `confirmation-full` rounds.
   - New review histories pause after five committed rounds or earlier if the first round after a step-back repeats issues without progress. Existing histories retain their original limits. A pause never certifies a design. Use [Phase 4](references/plan-protocol.md) to simplify, split, redesign or move executable checks for settled contracts into the implementation plan. A reasoned extension covers one more round.
   - Fixes `dual-plan`'s `step-back` counter bug (`step_backs_done += 1` AND `dirty_since_step_back = 0` on committed `step-back`), enforces `disposition-required` before next review, checks cross-round `review_baseline_sha256` (detecting source code / `REVIEW.md` / spec drift between clean rounds), and enforces strict unique-key JSON validation (`StrictJson.pm`) + frozen baseline rule anchor verification.
4. **Atomic `flock` Transactions & Safe Phase 6 Activation**:
   - Process-exit-safe `flock` + two-phase replayable `.pending.tx.json` (with 3-state Pre/Done/Conflict verification catching recreated archive sources and symlinks).
   - Independent Phase 5 non-seed JSONL & codification validation (closing `task.py validate`'s missing/seed-only gap).
   - Process-lifetime `.activation.lock`, dual-source fail-closed `after_start` hook probing, zero-exit hook warning detection, and shared `verify_activation_postconditions` across normal completion, crash recovery, and manual resolution.

## Design decisions and implementation checks

For new reviews, give each finding a severity and a `resolution_stage`. A `design` finding blocks design convergence until its contract is resolved. An `implementation` finding keeps its severity and creates a mandatory test scenario for an agreed contract. An `advisory` finding is optional. Reopen reasons distinguish an unresolved issue, a regression, a failure introduced by a revision and new evidence.

The coordinator copies the ledger's generated implementation checks into `implement.md`. Phase 5 checks the exact class ID, severity, invariant, entrypoint, scenario and expected result. Passing this gate confirms that the plan carries the checks forward. Running the tests and collecting evidence remain implementation responsibilities.

Existing review histories and open batches without `review_contract: 2` retain their previous gates. Resume through `/t3-tri-plan` and leave historical state intact.

## Required Host Tools (T3 Code)

`t3-tri-plan` requires T3 Code's orchestration MCP tools:
`orchestrator_capabilities`, `delegate_task`, `task_cancel`, `t3_thread_list`, and `t3_thread_read` (plus interactive prompting via `ask_question` when available).

## Installation

`t3-tri-plan` supports two distinct discovery mechanisms:
- **Marketplace plugin discovery**: registered in `.agents/plugins/marketplace.json`.
- **Global / project skill symlinks**: installed via `scripts/install-skills.sh` (which strictly checks symlink ownership and never overwrites or removes user-owned files/links):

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

Restart your T3 Code agent session after installing so the `t3-tri-plan` skill loads.

## Configuration & Overrides

With [T3 Workflow](../t3-workflow/README.md#local-model-settings) installed, open `/t3-model-settings` and select **Plan & review** to assign the three designers, blind judge, single reviewer and review council. Complete first-run setup and authorize providers in Tri-Plan. Explicit invocation options take precedence over panel choices.

- **User config** (independent from `t3-cr-loop`): `~/.config/t3-tri-plan/config.json` (override path with `T3_TRI_PLAN_CONFIG`). Guided interactively on first run (`reconfigure` to re-run).
- **Optional repo override**: `<repo-root>/.t3-tri-plan.json` (cannot set `authorizedProviders`; new providers require explicit user authorization).
- **Per-invocation overrides**:
  - `designers=antigravity/gemini-4-neon,claudeAgent/claude-opus-5-5,codex/gpt-6.2-sol`
  - `judge=codex/gpt-6.2-sol:high` (never altered indirectly by `single=` or `model=`)
  - `model=codex/gpt-6.2-sol` / `effort=high`
  - `council=antigravity/gemini-4-neon:high,claudeAgent/claude-opus-5-5:high,codex/gpt-6.2-sol:high`
  - `single=codex/gpt-6.2-sol:high` (Phase 3 only; conflicts with `model=`/`council=`)

## Compatibility Boundary with Native Trellis Entrypoints

- **Safe native handoff**: once `t3-tri-plan` completes Phase 6 (`activated`) and `check-freshness` passes, native Trellis implementation/check/finish-work steps can consume `task.json`, `prd.md`, `design.md`, `implement.md`, `implement.jsonl`, `check.jsonl`, and `planning-state.json`.
- **Unsafe native resume**: native `/trellis:dual-plan` and `/trellis:continue` freshness reroutes do not understand 3-candidate artifacts, `.tri-plan.lock`, `.pending.tx.json`, `active-run.json`, `review_baseline_sha256`, `design_revisions[]`, or `activation_uncertain`. Always use `/t3-tri-plan` to resume or re-plan a tri-plan task.

## Anonymous role inputs and v2/v3 receipts

For new batches the parent uses [blind-role.pl](scripts/blind-role.pl) to build a task from a claimed slot. New judge runs default to the v3 split-payload format (strict JSON metadata + `<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>` + raw Markdown design) while preserving full v2 and legacy v1 replay compatibility. The [receipt protocol](references/blind-receipts.md) describes the deterministic report, exact raw evidence, pre-reveal freeze and legacy replay. No Workflow installation is required.

新批次由父线程按已领取的角色生成匿名任务卡。评委独立核验证据，保留十二维判断、技术取舍和完整设计。脚本在揭示归属前生成报告并封存原始回执及摘要。旧批次沿用原协议，已锁定产物保持不变。共享工作区的盲审仍依赖只读约定和人工核验。

## Running Regression Tests

```bash
python3 -B plugins/t3-tri-plan/scripts/test-blind-v2.py
bash plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh
```
