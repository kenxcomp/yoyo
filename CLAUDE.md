# CLAUDE.md

## Project Overview

**yoyo** is a curated collection of Claude Code plugins, published via the marketplace system.

## Directory Structure

```
yoyo/
├── .claude-plugin/
│   └── marketplace.json      # Marketplace registry (lists all plugins with versions)
├── plugins/
│   ├── project-memory-updater/ # Plugin for CLAUDE.md auto-update detection
│   ├── darwin/               # Plugin for automatic error-fixing
│   ├── plan-guardian/        # Plugin for plan review workflow enforcement
│   ├── socratic-questioning/ # Plugin for Socratic clarification questions
│   ├── bug-fix-testcase/     # Plugin for regression test generation during bug fixes
│   ├── codex-cr-loop/        # Plugin for /codex:review loop with three completion modes
│   ├── t3-cr-loop/           # T3 Code-native multi-model review loop plugin (3 skills, council + single)
│   ├── t3-tri-plan/          # T3 Code-native triple-blind Trellis planning & design-review pipeline
│   ├── t3-workflow/          # T3 Code-native branch coordinator, Red/Blue adversarial TDD & task cleanup (3 skills)
│   └── form-base/            # MCP-backed HTML form & rich-response base (Claude Code + Codex)
└── CLAUDE.md                 # This file
```

## Plugin Structure

Each plugin follows this structure:

```
plugin-name/
├── .claude-plugin/
│   └── plugin.json           # Plugin metadata (name, version, description)
├── hooks/
│   └── hooks.json            # Hook definitions
├── skills/
│   └── skill-name/SKILL.md   # Skill documentation
├── commands/                 # Custom commands (reserved)
├── agents/                   # Custom agents (reserved)
└── README.md                 # Plugin documentation
```

### Plugins that ship an MCP server

`form-base` is the first plugin in this marketplace that bundles a local MCP server. The pattern:

```
form-base/
├── .claude-plugin/plugin.json
├── .mcp.json                  # tells Claude Code to spawn the bundled server
├── mcp-server/                 # publishable as @kenxyoyo/form-base-mcp
│   ├── package.json            # bin: form-base-mcp
│   ├── tsconfig.json
│   ├── src/                    # MCP entry, HTTP server, tool implementations
│   └── public/                 # browser-side HTML/CSS/JS served by the embedded HTTP
├── commands/, hooks/, skills/, scripts/  # standard plugin pieces
└── README.md / README_CN.md
```

Key wiring:
- `.mcp.json` uses `${CLAUDE_PLUGIN_ROOT}` so the server runs from the plugin directory:
  ```json
  { "mcpServers": { "form-base": { "command": "bun", "args": ["${CLAUDE_PLUGIN_ROOT}/mcp-server/src/index.ts"] } } }
  ```
- The MCP server starts an embedded HTTP server on `localhost:0` and serves both `/forms/<id>` (writable) and `/responses/<id>` (read-only) under that random port.
- All persistent state lives under `<cwd>/.form-base/` (project-scoped); the MCP server's own working directory is whatever Claude Code / Codex spawns it with.
- For Codex, install via `~/.codex/config.toml` referencing the same `mcp-server/src/index.ts` (or `bunx @kenxyoyo/form-base-mcp` once published).

## Development Guidelines

### Version Management (CRITICAL)

When updating a plugin, you **MUST** update versions in THREE places to ensure Claude Code detects the update:

| File | Location | Purpose |
|------|----------|---------|
| `plugin.json` | `plugins/<name>/.claude-plugin/plugin.json` | Plugin's own version |
| `marketplace.json` | `.claude-plugin/marketplace.json` | Marketplace registry version |
| `README.md` | (optional) Document version in changelog | User-facing documentation |

**Example version bump workflow:**

```bash
# 1. Update plugin.json
plugins/socratic-questioning/.claude-plugin/plugin.json
→ "version": "1.1.0"

# 2. Update marketplace.json (MUST match plugin.json)
.claude-plugin/marketplace.json
→ "version": "1.1.0"

# 3. Commit with version in message
git commit -m "feat: new feature in plugin-name v1.1.0"
```

**Why this matters:** If versions are not synced, users running `/plugin update` may not receive the latest changes even after merging to main.

### Hook Development

- Prefer `type: "command"` with shell scripts for reliable JSON output
- Use `type: "prompt"` only when LLM evaluation is necessary (note: JSON output is not guaranteed)
- For skill injection, use `SessionStart` hook with `additionalContext` in `hookSpecificOutput`
- Always set reasonable `timeout` (default: 30 seconds for prompts, 5 seconds for commands)

### Socratic Questioning Plugin Conventions

- **ALWAYS use multiple choice questions** with (A), (B), (C) options
- Ask ONE question at a time
- Focus on: Purpose → Constraints → Success Criteria
- Support bilingual (English/Chinese) responses

## Current Plugins

| Plugin | Version | Description |
|--------|---------|-------------|
| `project-memory-updater` | 2.0.0 | Auto-detect major updates and prompt for CLAUDE.md updates (skill-based) **v2.0.0**: renamed from `claude-md` (reserved `claude-` prefix fails `claude plugin validate`); install name changes, behavior unchanged. |
| `darwin` | 1.0.1 | Automatic error-fixing via dedicated agent, preserves main conversation context **v1.0.1**: quote `${CLAUDE_PLUGIN_ROOT}` in hook commands so install paths with spaces do not split. |
| `plan-guardian` | 1.5.2 | Non-blocking plan review via agent and `/plan-review` skill. **v1.3.0**: opt-out **codex review gate** — `PreToolUse:ExitPlanMode` hook blocks plan-mode exits until `/plan-guardian:codex-plan-review` loops `codex exec` against the plan and revises it until Codex emits the literal `NO_CONCERNS`; a sha256 sentinel (`./.plan-review/.codex-review-done`) confirms the exact plan was the one approved. `CODEX_PLAN_REVIEW=0` disables the gate; codex CLI missing → hook is a silent no-op. Per-round audit trail in `./.plan-review/codex-rounds/`. **v1.3.1**: the `codex exec` invocation in the slash command now mandates `< /dev/null` — in non-TTY contexts (Claude Code's Bash tool, agent runners) Codex otherwise treats the pipe stdin as a `<stdin>` prompt block and blocks indefinitely waiting for input. **v1.4.0**: new **`/plan-guardian:setup`** command fixes the repeated plan-mode permission prompts — the codex loop runs *while still in plan mode*, where Write/Edit/Bash prompt like `default` mode, so every `./.plan-review/` write + `codex exec` asks for approval. Root cause is plan mode, **not** the state-file location: `./.plan-review/` is a non-protected dir (correct, intentional); `.claude/` is a Claude Code **protected path** that would prompt *harder* (allow rules can't override it). Setup adds scoped allow-rules (`Edit/Write(.plan-review/**)`, `Bash(codex exec *)`, and a `Bash(<install-dir>/plan-guardian/*/scripts/plan-review-helper.sh *)` rule) to `~/.claude/settings.json` — shown + confirmed + backed up + idempotent jq-merge. The loop's `mkdir` and the fragile `printf\|shasum>file` sentinel pipe are consolidated into a pre-approvable `scripts/plan-review-helper.sh` (`init` / `sentinel <file>`, hash normalization byte-identical to the hook). Caveat: open upstream bugs where allowlist intermittently fails to suppress prompts under mode toggles. **v1.4.1**: helper allow-rule **wildcards the version segment** of the install path — `${CLAUDE_PLUGIN_ROOT}` is expanded by Claude Code (before the command runs) to a version-stamped cache dir (`…/plan-guardian/<version>`), so a pinned rule broke on every plugin update; there is no literal-`${CLAUDE_PLUGIN_ROOT}` rule because that form never reaches the permission matcher. **v1.5.0**: replaces the on-disk sha256 **sentinel** with an **inline review marker** carried inside the plan text. On convergence the codex loop appends `<!-- codex-reviewed:<token> -->` as the plan's **last line**; the `ExitPlanMode` hook strips that line, recomputes the token over the plan body, and allows the call iff it matches. The token is minted/verified by a single shared `plan-review-helper.sh digest` subcommand (so mint and verify can't drift): `h1:<sha256(secret"\n"body)>` when `CODEX_REVIEW_SECRET` is set (content-bound — revising the plan re-arms the gate), or the literal `l1:none` when unset (works, but spoofable; fine for single-user). The loop now writes **nothing** to disk in plan mode — the proof rides through `tool_input.plan`, the in-memory channel — which **eliminates the Write/Edit prompts entirely** and thus the upstream flaky-allow-list bug for the gate's core; only two Bash calls remain (`codex exec` + the digest mint), and `/plan-guardian:setup` is trimmed to those two `Bash()` rules (no more `Edit/Write(.plan-review/**)`). The hook still writes `./.plan-review/yoplan-pending.md` as a fallback copy, but that is a plain hook-process write (ungated). Implementation note: the deny-path heredoc is fed straight into `jq -Rs` rather than wrapped in `$(cat <<'EOF')` — macOS's stock bash 3.2.57 misparses a quoted heredoc nested in `$(...)` at runtime (executes the body as commands; `bash -n` does not catch it). **v1.5.1**: makes content-binding the **default**. `plan-review-helper.sh` now resolves the signing key in priority order — `$CODEX_REVIEW_SECRET` if set, else a **per-machine auto key file** `~/.claude/plan-guardian/secret` (`$CODEX_REVIEW_SECRET_FILE` overridable; generated `mode 600` via `openssl rand`/`/dev/urandom` on first use, `umask 077` + noclobber subshell so concurrent creators don't race), else the literal `l1:none` fallback **only** when no key can be established (unwritable `HOME` and no random source). So every user gets the content-bound `h1:` marker with zero setup, not the spoofable literal. The helper writes the key file as a plain shell `>` redirect (not Claude Code's Write tool), so `~/.claude/` being a protected path doesn't block it. **v1.5.2**: quote `${CLAUDE_PLUGIN_ROOT}` in hook commands so install paths with spaces do not split. |
| `socratic-questioning` | 2.0.1 | Clarify unclear prompts using multiple choice Socratic questions (skill-based) **v2.0.1**: quote `${CLAUDE_PLUGIN_ROOT}` in hook commands so install paths with spaces do not split. |
| `bug-fix-testcase` | 1.1.2 | End-to-end /bugfix command + subagent in isolated git worktree for regression tests **v1.1.2**: quote `${CLAUDE_PLUGIN_ROOT}` in hook commands so install paths with spaces do not split. |
| `codex-cr-loop` | 1.8.1 | Codex review loop until convergence; three completion modes (stop / merge / PR). The shared review body lives in `references/review-protocol.md` + `scripts/cr-review.sh` (see v1.7.0 below); the v1.2–v1.6 widening guard / auto-widening sweep described in older notes was removed in v1.7.0. **v1.3.0**: always-on interaction-logic guard pauses the loop and asks the user (via `form-base` form or inline) before any commit that would change user-visible interaction behavior (gestures, dialog/menu/sheet types, keyboard shortcuts, accessibility actions, navigation flow, default actions) — no env override; "no response" is never consent. **v1.4.0**: final report always ends with a Chinese **Business-impact summary** module — 3–8 lines when commits change user-observable behavior (功能/默认值/UI 交互/对外契约/文案 等),或固定字面值 `无业务逻辑影响` 在 commit 仅为纯代码层重构时(下游工具可据此字符串识别"无需回归")。 **v1.5.0**: preflight base-currency gate hard-stops each command before the first review round when the feature branch isn't built on top of its base (`git merge-base --is-ancestor "$BASE" HEAD` fails) — confirms with the user (rebase-first / abort, no "review anyway"), never auto-rebases; each command checks its own **auto-detected default branch** (`origin/<default>` for `/cr-loop` + `/cr-loop-pr`, local `<default>` for `/cr-loop-merge`; `main`/`master`/any, resolved via a local `git symbolic-ref refs/remotes/origin/HEAD` read — no network); disable the gate via `CR_LOOP_REQUIRE_REBASED=0`. **v1.6.0**: `/cr-loop-pr` only — new `CR_PR_AUTO_REBASE` (default ON) adds **step 8.0**, which after convergence and before the push re-fetches `${CR_PR_REMOTE:-origin}/${CR_PR_BASE:-main}` and, if it advanced *during* the loop, rebases the feature branch onto it + runs one confirmation review round before opening the PR (conflict → `git rebase --abort` + defer; updating an *existing* PR after the rebase uses a user-confirmed `--force-with-lease`, never a bare `--force`; "no response" ≠ consent). This replaces the old precondition-(e) defer for the base-moved-during-loop case — set `CR_PR_AUTO_REBASE=0` to restore that defer-and-handoff behavior. The preflight base-currency gate is unchanged (still never auto-rebases; it only catches a branch that *starts* stale). `/cr-loop` + `/cr-loop-merge` are untouched. Also fixed a stale row in `/cr-loop-pr`'s "Differences" table that mischaracterized `/cr-loop` as pushing. **v1.7.0**: new review protocol shared by all three commands — `references/review-protocol.md` (authoritative steps 2–7 + shared 9a/9b, read via `${CLAUDE_PLUGIN_ROOT}`) and `scripts/cr-review.sh` (reviewer runner + ledger). Reviewer switched from `codex-companion.mjs review` (no custom prompt, `spawnSync ENOBUFS` > 1 MiB) to detached `codex exec --sandbox read-only -c model_reasoning_effort=high … < /dev/null` (perl `POSIX::setsid` since macOS lacks `setsid`; tracked by PID file). Modes `full` (round 1) / `incremental` (`git diff <last-reviewed>..HEAD`) / `step-back` (whole diff + full ledger: recurring classes → approach change). Class-format findings `Pattern / Instances / Fix / Prevent`, returned as strict JSON via `codex exec --output-schema references/review-output.schema.json` and validated/rendered by `scripts/parse-review.pl` (perl core JSON::PP) — the verdict is never parsed from prose (the plugin's own first step-back: regex verdict parsing reopened three rounds in a row); `scripts/test-cr-review.sh` is the regression table. Per-branch append-only ledger with stable ids `C1…` under `$(git rev-parse --git-common-dir)/cr-loop/<branch>/` — no repeats, reopened classes cite `[Cn]`. Convergence = two consecutive clean rounds on one HEAD, the second a `full` round. `CR_LOOP_ROUND_CAP` now defaults to 3 dirty rounds → mandatory step-back; `CR_LOOP_MAX_STEP_BACKS=1` → then ask the user. Recurring classes (≥2 rounds / named by step-back) must ship a prevention artifact (lint rule, source-guard test, or `REVIEW.md` entry, created lazily). **Breaking**: `CR_LOOP_ROUND_CAP` semantics, `codex` CLI required, `CR_LOOP_WIDEN_AFTER` ignored, `CR_LOOP_AUTO_WIDEN=0` / `CR_LOOP_MAX_WIDENING_SWEEPS` mapped to `CR_LOOP_MAX_STEP_BACKS` with a warning. Also fixed `/cr-loop-pr` drafting on `CR_PR_DRAFT=0` and its Kenotex-specific PR test plan. **v1.8.0**: "the change can't edit the checks that review it" — review rules (`REVIEW.md` / `AGENTS.md` / `AGENTS.override.md` / `CLAUDE.md`) are read from the pinned base commit via `git show <base_sha>:<path>` (new `scripts/review-rules.sh`), never the branch's worktree, and `codex exec` runs with `-c project_doc_max_bytes=0` (probe-verified: without it Codex auto-injects the worktree `AGENTS.md`; user-level `~/.codex/AGENTS.md` still loads). Branch edits to rule files are classified deterministically (line-based, not by the reviewer, so the output schema is unchanged): additive → allowed but never a rule for this branch; removed/rewritten/deleted → an otherwise clean round returns `VERDICT=needs-human` (protocol 4h; not clean, not dirty) until a person approves via `cr-review.sh ack-rules <RULES_FP>`, bound to a hash of those edits. `finish` head-drift (exit 3) now also catches HEAD moving away and back (reflog length) and uncommitted tracked edits during a round (`REASON=`); pre-1.8.0 round metas keep the HEAD-only check. **v1.8.1**: transactional `pending.tx` recovery across all locked writers (`scripts/cr-tx.sh`) with atomic full-file ledger/state replacement and superseded-round rejection; persisted `clean_streak` + strict `mark-converged` proof (separating 2-round convergence from `--post-rebase` confirmation) + atomic `ack-rules` (refusing `dirty` clean credit); `.gitattributes`-immune raw-blob rule scan (`--no-relative --no-abbrev --ignore-submodules=none`) catching binary/symlink/gitlink rules; strict recursive-descent JSON parser rejecting duplicate keys, extra properties, non-string scalars, and duplicate non-empty `reopens`; post-convergence `RECURRING` scoping; fail-closed `tree_fp` v2 (including non-handoff untracked files); `ps -ww` runner verification; bounded `wait` backoff; `/cr-loop-pr` Step 8.0 base propagation + pre-rebase pinned lease + pre-push coverage check. |
| `t3-cr-loop` | 1.4.1 | T3 Code-native multi-model review loop plugin (registered in `.agents/plugins/marketplace.json`, 3 skills: `t3-cr-loop`, `t3-cr-loop-merge`, `t3-cr-loop-pr`, plus `scripts/install-skills.sh`). Queries live host providers/models via `orchestrator_capabilities`, guides first-run setup of `~/.config/t3-cr-loop/config.json` (default single reviewer + multi-select council reviewers + unified-intersection or per-model effort mapped to `thought_level`/`effort`/`reasoningEffort`), supports project `.t3-cr-loop.json` (with `authorizedProviders` gate) and per-invocation overrides. Runs parallel `delegate_task` (`role: "review"`, `isolation: "shared"`, `mode: "async"`) council reviews on `initial-full` and `step-back` rounds (pre-recommending `gemini-4-neon`, `claude-opus-5-5`, `gpt-6.2-sol`), default single model on `incremental`/`confirmation-full`/`post-rebase-confirmation`, atomic CAS `active_round` recovery across async turns, strict JSON validation, base-sourced rule gate, always-on 5a interaction guard, T3 native `pull_request_*` verification (`gh` fallback), and mandatory Chinese business-impact summary. **v1.1.0**: adds Step `4r` low-ROI edge-case known-risk confirmation gate (`t3-cr-state.sh accept-risk`, fail-closed when `P0 > 0 || P1 > 0` or on tree/HEAD drift, never bypassing `4h` rule-edit approval): full/step-back/post-rebase rounds converge immediately when all P2 edge cases are user-accepted (`NEXT_ACTION=converged`), incremental rounds record `accepted-risk` and run 1 `confirmation-full` round (`NEXT_ACTION=confirmation-full`), partial acceptance fixes remaining classes, and all accepted risks are reported in Step 9b and PR bodies. **v1.2.0**: adds structural anti-loop convergence guards — (1) convergence-only `confirmation-full` / `post-rebase-confirmation` prompt scope + `CONFIRMATION_NEW_P2_ONLY=1` flag mandating immediate Step `4r` escalation (also mandated on late rounds `rounds_in_cycle >= 4` with `RISK_ACCEPTABLE=1`), (2) per-class reopen circuit breaker (`CR_LOOP_MAX_CLASS_REOPENS=2`, `knobs.maxClassReopens`) escalating early to structural `step-back` (forbidding per-callsite `guard` patches) or `STOP_REASON=class-reopen-exhausted`, and (3) hard per-cycle round budget (`CR_LOOP_MAX_ROUNDS=8`, `knobs.maxRounds`, `STOP_REASON=max-rounds-reached`) + read-only `t3-cr-state.sh diagnose` root-cause health report, banning inertial "+1 step-back" recommendations at Step `4c`. **v1.2.1**: adds hard near-point dispatch guardrails in `review-protocol.md` Step `3b` and all three `SKILL.md` entrypoints explicitly banning `create_threads`/`t3_thread_launch` as a substitute for `delegate_task`, documenting Universal ACP Fallback via `T3_ACP_MCP_NODE`, and failing closed if neither is available. **v1.3.0**: codifies the single-source tiered testing policy (`5b` minimal focused single-platform tests, `4s` module-boundary tests, shared Step 8 Final Full Verification Gate enforced by `t3-cr-state.sh verify-final-gate` checking clean tree, pinned `HEAD`, `CONVERGENCE_RECORDED=1`/`POST_REBASE_CONFIRMED=1`, and range-scoped `git diff --check "$BASE_SHA...$HEAD"`), splits cold-path exception/recovery/fallback procedures into on-demand `references/edge-cases.md` & `references/pr-fallback-and-recovery.md`, and adds two-tier `Tests` / PR `## Test plan` reporting. **v1.4.0**: replaces the generic severity line in generated reviewer prompts with a project-agnostic strict positive P0/P1 dual-bar + default-downgrade rubric, adds class-scope `--scope-boundary` policy exemption on `accept-risk`, adds fail-closed late-round P1 downgrade appeal (`t3-cr-state.sh downgrade-p1`, strictly `P0=0 && rounds_in_cycle >= 3` with explicit user confirmation → Step `4r`, also surfaced in `diagnose`), and adds `CR_LOOP_TIER=high-risk|ui-light` (`init --tier` / `knobs.tier`) presets (`high-risk`: 3/8/4r≥4; `ui-light`: 2/4/4r≥2 via `RISK_PROMPT_MANDATORY=1`), while updating recommended onboarding efforts (`defaultReviewer` `gpt-6.2-sol` `medium`, `council` `gemini-4-neon`/`gpt-6.2-sol`/`claude-opus-5-5` all `high`). **v1.4.1**: ships deterministic fail-closed `scripts/t3-delegate-dispatch.sh` for ACP `delegate_task` dispatch (omits `runtimeMode` by default, rejects `approval-required` unless explicitly opted in, validates strict `role` enum & allowed keys) and codifies the `runtimeMode` / allowed-fields contract in `review-protocol.md` and all three `SKILL.md` entrypoints. |
| `t3-tri-plan` | 1.0.2 | T3 Code-native triple-blind Trellis planning & design-review convergence plugin (registered in `.agents/plugins/marketplace.json`, skill `t3-tri-plan`, independent config `~/.config/t3-tri-plan/config.json`, ownership-checked `scripts/install-skills.sh`). Works across any Trellis repo without modifying repo-local `dual-plan.md` or `workflow.md`. Runs 3 parallel read-only blind design candidates via `delegate_task`, evaluates them in a zero-history anonymous Blind Judge that locks `blind-eval.json`, `synthesis-body-locked.md`, and `initial-design.md` before `reveal-blind-map`, then runs a multi-model council/default Phase 3–4 design-review convergence loop (fixing `dual-plan`'s `step-back` reset bug, enforcing `disposition-required`, cross-round `review_baseline_sha256` with component-isolated `ack-wording-closure`, `StrictJson.pm` unique-key validation, and contiguous `design_revisions[]`). Powered by Perl `flock` + 3-state replayable `.pending.tx.json`, read-only stale-callback precheck, `worktree_fp` v3, Phase 5 non-seed JSONL/codification gates, and `.activation.lock` Phase 6 activation with shared `verify_activation_postconditions` and fail-closed hook probing. **v1.0.1**: adds near-point `create_threads`/`t3_thread_launch` prohibition + Universal ACP Fallback guardrail in Section 3 and aligns Phase 6 handoff with `t3-branch-coordinator` 3-stage `freshContext: true` orchestration. **v1.0.2**: ships deterministic fail-closed `scripts/t3-delegate-dispatch.sh` for ACP `delegate_task` dispatch (omits `runtimeMode` by default, rejects `approval-required`, validates strict `role` enum & allowed fields) and codifies the `runtimeMode`/allowed-fields guardrail in `plan-protocol.md` & `SKILL.md` to prevent post-compaction payload drift. |
| `t3-workflow` | 1.3.3 | T3 Code-native branch orchestration, Red/Blue adversarial TDD, and task wrap-up cleanup plugin (registered in `.agents/plugins/marketplace.json`, 3 skills: `t3-branch-coordinator`, `t3-tdd-adversarial`, `t3-task-cleanup`, plus `scripts/install-skills.sh` and `scripts/t3-workflow-state.sh`). `t3-branch-coordinator` bootstraps/binds `<TARGET_BRANCH>`, interviews requirements, enforces PR Scope & Subsystem-Boundary Budget, runs dual-model UI mockups (`gemini-4-neon high` + `claude-opus-5-5 high`), defines final-SHA completion evidence, and orchestrates governed top-level task sessions via `t3_thread_launch` + same-thread `freshContext: true` stage handoffs. `t3-tdd-adversarial` executes contract-first Red/Blue parallel worktree TDD (`claude-opus-5-5 high` Blue; `gemini-4-hydrogen high` or `gpt-6.2-sol high` Red; read-only `gpt-6.2-sol high` Arbiter on deadlock) with audited single net-patch allowlist gates, per-ID observable red-to-green verification, Implementation-vs-Plan Calibration Gate, exact PR-diff coverage (`REVIEWED_BASE_SHA == PR_MB`), and exact-SHA refspec pushing. `t3-task-cleanup` runs fail-closed task-scoped cleanup restoring authoritative ownership manifests from `t3-workflow-state.json` (`--ignored=traditional` file-by-file deletion, authoritative T3 identity & exclusivity worktree removal, dry-run-checked scoped `worktree prune`, atomic `git update-ref -d` temp-branch deletion, unused session-owned simulator shutdown/delete + `DerivedData` output cleanup, and `git status` + `df -h .` reporting). **v1.0.1–v1.2.1**: CR fix routing (`BLUE` for P0/P1/`step-back`), `SIMULATORS[]`/`BUILD_OUTPUTS[]` cleanup, small low-risk direct PR bypass, on-demand/pre-`settle` cleanup deferral, and PR Scope & Subsystem-Boundary Budget. **v1.3.0**: adds full 3-stage same-thread `freshContext: true` context isolation (Stage 1 Planning → Stage 2 Implementation + mandatory Implementation-vs-Plan Calibration Gate → Stage 3 CR & PR, with optional `t3_thread_configure` per stage and standalone `/clear` fallback; small direct tasks stay single-stage), plus worktree-private persistent state script `scripts/t3-workflow-state.sh` (`$(git rev-parse --git-dir)/t3-workflow-state.json`, invisible to `git status`/`tree-clean`, schema-validated + Perl `flock`) and regression suite `scripts/test-t3-workflow-state.sh` so `Merge State Record`, `planCalibration`, and ownership manifests survive `freshContext: true` cleanly through `/t3-task-cleanup`. **v1.3.1**: aligns Stage 3 CR fix loops (`t3-branch-coordinator` & `t3-tdd-adversarial`) with `t3-cr-loop` v1.3.0 single-source tiered testing (no duplicate full runs on the same SHA, refreshing `record-calibration` whenever `HEAD` changed or full verification wasn't yet persisted) and splits cold-path templates, UI gate, crash recovery, failure triage, replay, and rebase/PR fallback into on-demand `references/coordinator-templates.md` & `references/tdd-recovery-and-edge-cases.md`. **v1.3.2**: adds explicit PR risk-tier routing (`CR_LOOP_TIER=high-risk` vs `ui-light`) in `t3-branch-coordinator` Step 2 and Stage 3 handoff template (`coordinator-templates.md`), and raises default `BLUE` & UI Designer B (`claudeAgent/claude-opus-5-5`) effort from `medium` to `high`. **v1.3.3**: ships deterministic fail-closed `scripts/t3-delegate-dispatch.sh` for ACP `delegate_task` dispatch (omits `runtimeMode`, rejects `approval-required`, validates strict `role` enum & allowed fields) across `t3-branch-coordinator`, `t3-tdd-adversarial`, and `coordinator-templates.md`. |
| `form-base` | 1.1.1 | MCP-backed HTML interaction base for Claude Code + Codex: forms (radio/checkbox/text/markdown + color/font/slider), rich-response views, and a SessionStart-injected role persona (product-manager default; developer / lawyer / null via `/form-base:role`). Role shapes answer style only. **v1.1.1**: quote `${CLAUDE_PLUGIN_ROOT}` in hook commands so install paths with spaces do not split. |

## Lessons Learned

### 2024-01: Plugin Version Sync Issue

**Problem:** After merging plugin changes to main, `/plugin update` did not pick up the new changes.

**Root Cause:**
1. `plugin.json` was missing the `version` field
2. `marketplace.json` version was not updated to match

**Solution:**
1. Added `version` field to all `plugin.json` files
2. Ensured `marketplace.json` versions match `plugin.json` versions
3. Established workflow: always update both files when releasing new versions

**Takeaway:** Version numbers are critical for Claude Code's plugin update detection mechanism.
