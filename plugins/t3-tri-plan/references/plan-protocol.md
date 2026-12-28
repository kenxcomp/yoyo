# t3-tri-plan Authoritative Protocol (v1.0.2)

This document defines the complete orchestration protocol for `/t3-tri-plan`. Every state transition MUST execute through `<PLUGIN_ROOT>/scripts/t3-tri-plan-state.sh` (backed by Perl `Fcntl::flock`, two-phase replayable `.pending.tx.json`, and `StrictJson.pm` unique-key JSON parsing).

---

## 1. Compatibility Contract & Security Boundary

### Artifact vs Entrypoint Compatibility
- **Artifact compatibility (native Trellis readable once Phase 6 is ready/activated)**:
  - Standard Trellis artifacts: `task.json`, `prd.md`, `design.md`, `implement.md`, `implement.jsonl`, `check.jsonl`.
  - `<TASK>/research/plans/planning-state.json`: keeps backward-compatible top-level `phases["0"|"1"|"2"|"5"|"6"]`, `review`, and `authorization` fields (all 64-char SHA-256), plus tri-plan metadata (`pipeline: "t3-tri-plan"`, `schema_version: 2`, `generation`, `owner_generation`, `design_revisions`, `blind_map`, `orphaned_attempts`, `phases["6"].activation`).
- **Entrypoint compatibility (honest boundary)**:
  - Repository-native `/trellis:dual-plan` and `/trellis:continue` freshness reroutes expect fixed `claude.md` + `codex.md` and do NOT acquire `.tri-plan.lock` or verify `.pending.tx.json`, `active-run.json`, `review_baseline_sha256`, `design_revisions[]`, non-seed JSONL, or `activation_uncertain`.
  - Therefore **`/t3-tri-plan` is the ONLY safe resume and re-planning entrypoint for `t3-tri-plan` tasks.**
  - **First transition to implementation** MUST go through `t3-tri-plan` Phase 6 (`check-freshness` + `activate-task` → `activated`), after which native Trellis implementation/check/finish-work steps may take over. `phases["6"].state == "ready"` is a valid standalone read-only planning deliverable when implementation is not yet authorized.
- **Legacy `dual-plan` detection**:
  - Run `bash "$TRI_STATE" inspect-task --task "$TASK"`.
  - If `TASK_KIND=LEGACY_DUAL_PLAN`, default to recommending `/trellis:dual-plan`. Only run `migrate-legacy --task "$TASK" --confirm` when the user explicitly confirms migration. Migration preserves legacy artifacts untouched and marks unproven stages, short hashes (`<64` hex), and mismatched legacy `user_decision` hashes as `needs-reverification` (never auto-passing Phase 6).

### Honest T3 Code Shared-Workspace & Locking Boundaries
- `t3-tri-plan` dispatches Phase 1 designers, Phase 2a blind judge, and Phase 3 reviewers with `delegate_task(..., isolation: "shared", mode: "async")`.
- **Protocol-level isolation**: T3 `delegate_task` in `shared` mode has no OS read-only sandbox and providers may auto-load local workspace files/instructions at startup. Independence and blindness are enforced by zero parent history + read-only prompt prohibitions + zero disk writes by children + shuffled anonymous candidate files + pre-reveal lock of `blind-eval.json`, `synthesis-body-locked.md`, and `initial-design.md`.
- **Observable drift scope (`worktree_fp` v3)**: captures `HEAD`, reflog count, staged blobs, and full content SHA-256 of ALL modified tracked files and non-ignored untracked files (including re-edits to pre-existing `M` and `??` files), excluding only engine runtime paths (`planning-state.json`, `active-run.json`, `.pending.tx.json`, `.tri-plan.lock`, `.activation.lock`, `.tx-staging/`, `runs/`). **Outside visibility**: gitignored files, edits made and reverted mid-run, and attribution of external concurrent edits.
- **Locking (`flock`)**: `.tri-plan.lock` and `.activation.lock` coordinate `t3-tri-plan` CLI invocations only (and release automatically on process crash). External non-cooperating processes can write during the TOCTOU window between pre-hash verification and `rename`; if overwritten by expected bytes, post-facto hashing cannot detect that lost external edit — drift detection guarantees cover observable post-write drift only.
- **Language & User-Interaction Boundary**: write ALL planning artifacts (`prd.md`, `design.md`, `implement.md`, `synthesis.md`, `review-ledger.md`), delegate prompts/replies (Phase 1 designers, Phase 2a blind judge, Phase 3 reviewers), new `product_decisions` forwarded into `blind-role.pl`, disposition notes, and coordinator/dispatcher escalations strictly in **English**. **Orchestrated vs Standalone Approval Routing**: when running inside an orchestrated task worker (`t3-branch-coordinator` / `t3-branch-dispatcher`), NEVER hold direct user chats or invoke interactive user prompt tools (`ask_question`) — throughout §§0–6 below, every human-decision/approval step (`0c`, `0d`, Phase 1 degraded approval, Phase 2a `product_forks[]`, Phase 4d stops, Phase 6 `activation_uncertain`) MUST pause and escalate in **English** via the worker `decision.required` / `blocked` incident channel (`references/incident.md`), waiting for coordinator resolution (preserving host-required approval mechanics). Only when `/t3-tri-plan` is invoked directly by a human user (standalone) should interactive chat questions (`ask_question`/chat) and summaries match the user's language (normalizing new user answers into English before first projection while preserving historical bound receipts byte-for-byte).

---

## 2. Step 0 — Host Preflight, Capabilities & Configuration

### Universal ACP Fallback (All T3 MCP Tools)
Whenever ANY required T3 MCP tool (`orchestrator_capabilities`, `delegate_task`, `task_cancel`, `t3_thread_list`, `t3_thread_read`) is absent from native tool declarations and `T3_ACP_MCP_NODE` is present:
- For `delegate_task`: **ALWAYS** dispatch via `bash "$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh"` (deterministic payload builder; never hand-assemble JSON or pass `runtimeMode: "approval-required"`).
- For other tools (`orchestrator_capabilities`, `task_cancel`, `t3_thread_list`, `t3_thread_read`):
```bash
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'
```
**NEVER** substitute `create_threads` or `t3_thread_launch` for `delegate_task`; if neither the native tool nor `T3_ACP_MCP_NODE` is available, **STOP and report the missing capability**.

### 0a. Trellis Preflight
```bash
bash "$TRI_STATE" preflight-trellis --repo "$REPO_ROOT"
```
Verify `TRELLIS_COMPAT=ok` or `degraded` (never guess paths if `.trellis/` is missing or `unsupported`). Read `.trellis/workflow.md`'s **Authorization and Completion** if present.

### 0b. Live Host Model Discovery
Call `orchestrator_capabilities` once per thread. Keep providers where `canRunChildTask == true` (and `canRunCrossProviderChildTask == true` for cross-provider targets).
- If a configured or requested model is absent from the short list and a provider reports `omittedModels > 0`, call `orchestrator_capabilities(search: "<model>")` before declaring it unavailable.
- Save the raw JSON response to a temp file `$CAPS_JSON`.

### 0c. First-Run Setup (`CONFIGURED=0` or `reconfigure`)
User config lives at `${T3_TRI_PLAN_CONFIG:-$HOME/.config/t3-tri-plan/config.json}` (independent of `t3-cr-loop`). Optional repo override lives at `<repo-root>/.t3-tri-plan.json` (strictly forbidden from specifying `authorizedProviders`).

When `config-show` reports `CONFIGURED=0` or user passed `reconfigure`:
1. Display live available providers, models, and exact effort option enums (`thought_level`, `effort`, `reasoningEffort`).
2. Guide interactive setup (standalone: `ask_question` / chat in the user's language; orchestrated: pause & escalate via `blocked` / `decision.required` in English to coordinator/dispatcher):
   - **Phase 1 blind designers (multi-select)**: pre-recommend available subset of `antigravity/gemini-4-neon`, `claudeAgent/claude-opus-5-5`, `codex/gpt-6.2-sol`, plus unified strict-intersection effort or per-model effort.
   - **Phase 3 default single reviewer** (also inherited by Phase 2a blind judge unless `judge` is separately set) + effort from its exact allowed enum.
   - **Phase 3 council reviewers** (`initial-full` & `step-back`): offer quick option **"Same as Phase 1 designers (Recommended)"** or custom multi-select + effort.
3. Save confirmed config via `bash "$TRI_STATE" config-set --file "$TMP_CFG"`, setting `authorizedProviders` to the approved `providerInstanceId`s.

### 0d. Resolve Effective Config & Provider Authorization
Use the installed panel adapter at `$PLUGIN_ROOT/../t3-workflow/model-settings/panel.py` or `../../model-settings/panel.py` from the **real directory** of `~/.agents/skills/t3-model-settings`. Export `T3_MODEL_WORKFLOW` pointing to the task’s worktree-private workflow state (scope and explicit pins only). Standalone: export `T3_MODEL_THREAD` and `T3_MODEL_TASK` with current thread and stable unique task ID, reusing the panel ID when supplied. Only if the adapter is absent use `bash "$TRI_STATE" config-show --repo "$REPO_ROOT"` with the same arguments after `--`. Never bypass adapter errors.

Precedence per role: invocation > panel task/thread/project > repo config > panel global > native user config. `reconfigure` changes only the native user settings.

On resume, pass the Trellis task directory as `--task "$TASK"` to both preflight and batch selection so they honor the saved project-config decision. Keep it **after** the adapter's `--` and include it in the native fallback. Omit it only before a new task directory exists.

```bash
python3 "$PANEL" config-show --kind plan --script "$TRI_STATE" --repo "$REPO_ROOT" -- \
  --task "$TASK" --capabilities "$CAPS_JSON" \
  [--override-designers ...] [--override-judge ...] [--override-model ...] \
  [--override-effort ...] [--override-council ...] [--single ...] [--allow-non-tri] \
  [--ignore-project-config | --use-project-config]
```
- **Precedence & conflict table**:
  - `designers=`: replaces Phase 1 group (requires 3 distinct `provider/model` unless `--allow-non-tri`).
  - `judge=`: overrides Phase 2a blind judge ONLY. When omitted from config, `judge` inherits config `defaultReviewer` — **`single=` and `model=` NEVER alter `judge`**.
  - `single=`: forces Phase 3 (`defaultReviewer` and `reviewCouncil`); conflicts with `model=` or `council=` (exit 3).
  - Inline `:effort` wins over global `effort=`. When `effortMode == "unified"`, `unifiedEffort` is validated against the strict intersection and applied to EVERY member's emitted `options`. Models without an effort option reject non-empty effort values.
  - Each resolved target emits `*_PROVIDER`, `*_DRIVER_KIND`, `*_MODEL`, and `*_OPTIONS` for `delegate_task.target`.
- **Exit 3 (`CONFIG_VALID=0`)**: report every `CONFIG_ERROR=` verbatim and escalate for fix/reconfigure (standalone: ask user directly; orchestrated: pause via `blocked` / `decision.required` in English). **Never silently substitute models or clamp effort.**
- **`NEEDS_PROVIDER_AUTH=1`**: pause and request authorization (`config-authorize-provider <id>`), ignore project override (`--ignore-project-config` on `config-show` AND persisted via `commit-phase0 --ignore-project-config` so `commit-phase1`/`next-review` consume the same effective knobs on resume), or abort (standalone: ask user directly; orchestrated: escalate via `decision.required` in English).

---

## 3. Unified Async Dispatch, Reconciliation & Takeover Contract

Applies identically to **Phase 1 (`phase1-design`)**, **Phase 2a (`phase2-judge`)**, and **Phase 3 (`phase3-review`)**.

### Refresh before each new batch

Step 0 is preflight. With the adapter installed, immediately before each **new** `prepare-design`, `prepare-judge` or `prepare-review`, run:
```bash
python3 "$PANEL" batch --repo "$REPO_ROOT" --id "$BATCH_ID" --roles "$ROLE" \
  --script "$TRI_STATE" --capabilities "$CAPS_JSON" -- --task "$TASK" "${INVOCATION_ARGS[@]}"
```
Use one new UUID per batch. Carry forward only explicit invocation overrides and project flags, never previous resolved values. Stop on failure and follow Step 0 authorization/configuration handling. Keep the receipt with the run. For design use `DESIGNERS` and write `.targets` to DESIGNERS_JSON. For judging use `JUDGE` and write `.targets[0]` to JUDGE_JSON. For every new review use `PLAN_COUNCIL` on initial-full/step-back, otherwise `PLAN_REVIEWER`, writing `.targets` to REVIEWERS_JSON. Keep these files outside the checkout. Preserve blind shuffling and dispatch each slot from its prepared target. On retry/resume preserve original slot targets and batch ID. If the adapter is absent repeat native Step 0d for each new batch.

### Dispatching Slots (Parallel Within One Turn)
For each slot to launch:
1. **Claim atomically under `flock` BEFORE calling `delegate_task`**:
   ```bash
   bash "$TRI_STATE" claim-slot --task "$TASK" --run-id "$RUN_ID" --slot "$SLOT" \
     --owner "$PARENT_THREAD_ID" --owner-gen "$OWNER_GEN" --generation "$GEN"
   ```
   Capture `ATTEMPT`, `CLIENT_REQUEST_ID`, and `CORRELATION_MARKER` (`[tri-plan:<run_id>:g<g>:og<og>:<slot>:a<att>:cid<cid>]`).
   For **new Phase 1 and 2a batches**, the parent builds the complete task from this fresh claim. Keep temporary files private and outside the worktree.
   ```bash
   perl "$PLUGIN_ROOT/scripts/blind-role.pl" --repo "$REPO_ROOT" --task "$TASK" \
     --marker "$CORRELATION_MARKER" > "$TASK_FILE"
   ```
   Use only on success. Preserve line one exactly. Native dispatch copies this payload once. ACP consumes the file directly. Do not append full state, schema, prior analysis, model settings or attribution. The generator checks the active slot, worktree, PRD and anonymous candidate hashes. If a check fails, stop and reconcile the claim before any retry. The approved files must be independently readable in the shared worktree. Never send another worktree's paths. An unknown dispatch outcome always follows §3 recovery, even if a marker can still be rendered.
2. **Call `delegate_task` (HARD DISPATCH GUARDRAIL — NEVER USE `create_threads` / `t3_thread_launch`)**:
   - **HARD PROHIBITION**: **NEVER** substitute `create_threads` or `t3_thread_launch` for `delegate_task`. **NEVER** pass `runtimeMode: "approval-required"` (`approval-required` is NOT a read-only sandbox — it blocks read-only commands with approval prompts; omit `runtimeMode` so children inherit parent mode; read-only safety is enforced by prompt + `worktree_fp`).
   - **Allowed `delegate_task` fields ONLY** (never mix `prompt`/`workspaceStrategy`/`await` from `create_threads`): `task` (line 1 = `"$CORRELATION_MARKER"` + pinned header + canonical prompt), `target` (`{ providerInstanceId, driverKind, model, options }`), `title` (`"$CORRELATION_MARKER $SHORT_DESC"`), `role` (`"design"` for Phase 1; `"review"` for Phase 2a & Phase 3 — enum `implementation|research|review|design|test|general`, never `"reviewer"`), `isolation: "shared"`, `mode: "async"`, `clientRequestId: "$CLIENT_REQUEST_ID"`.
   - **ACP Fallback**: if `delegate_task` is absent from native tools and `T3_ACP_MCP_NODE` is set, **ALWAYS** invoke `bash "$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh" --provider "$PROV" --driver-kind "$DRIVER_KIND" --model "$MODEL" --options-json "$OPTS_JSON" --role "$ROLE" --isolation shared --mode async --client-request-id "$CLIENT_REQUEST_ID" --title "$TITLE" --task-file "$TASK_FILE"` (if neither native tool nor `T3_ACP_MCP_NODE` exists, **STOP**).
3. **Record dispatch immediately**:
   ```bash
   bash "$TRI_STATE" record-dispatch --task "$TASK" --run-id "$RUN_ID" --generation "$GEN" \
     --owner "$PARENT_THREAD_ID" --owner-gen "$OWNER_GEN" --slot "$SLOT" --attempt "$ATTEMPT" \
     --task-id "$TASK_ID" --child-thread-id "$CHILD_THREAD_ID" --child-run-id "$CHILD_RUN_ID"
   ```
4. **End your turn and wait for wakeups.** Never poll (`task_status`, `sleep`, timers). Mention every launched child thread verbatim by its `link`.

### Crash Recovery & Reconciliation
Check open run via `bash "$TRI_STATE" run-summary --task "$TASK"`:
- **Resuming frozen targets**: re-check provider authorization/capabilities for the frozen slot targets stored in `active-run.json`; never swap models silently mid-run.
- **Slot stuck in `dispatching` (unknown dispatch outcome / lost `task_id`)**:
  1. Paginate `t3_thread_list(includeSubagents: true)` (`cursor`) across all subagent threads belonging to `owner_thread_id`. Use title match as a fast-path hint ONLY — **never skip threads whose title changed**.
  2. For candidate child threads, call `t3_thread_read(threadId, view: "messages", afterPosition: -1)` and verify message 0 contains the exact immutable `CORRELATION_MARKER`.
  3. **1 exact match + terminal `completed`**: locate the terminal assistant message belonging to `child_run_id` via `t3_thread_read(threadId, view: "messages")`, paginate `itemId` + `textOffset = nextTextOffset` until `nextTextOffset` is absent, save verbatim to `$RAW_FILE`, and run single-transaction:
     ```bash
     bash "$TRI_STATE" reconcile-and-record-result --task "$TASK" --run-id "$RUN_ID" \
       --generation "$GEN" --owner "$PARENT_THREAD_ID" --owner-gen "$OWNER_GEN" \
       --slot "$SLOT" --attempt "$ATTEMPT" --child-thread-id "$CHILD_THREAD_ID" \
       --child-run-id "$CHILD_RUN_ID" --input "$RAW_FILE"
     ```
  4. **1 exact match + terminal `failed` / `cancelled` / `interrupted`** (may have no final body): run:
     ```bash
     bash "$TRI_STATE" reconcile-terminal-error --task "$TASK" --run-id "$RUN_ID" \
       --generation "$GEN" --owner "$PARENT_THREAD_ID" --owner-gen "$OWNER_GEN" \
       --slot "$SLOT" --attempt "$ATTEMPT" --child-thread-id "$CHILD_THREAD_ID" \
       --child-run-id "$CHILD_RUN_ID" --state failed|cancelled --reason "..."
     ```
  5. **1 exact match still running/waiting, OR 0 / >1 matches**: transition slot to `needs_reconcile` (`update-slot --state needs_reconcile [--reconciled-child-thread-id ...]`) and pause for user choice. Exit `needs_reconcile` ONLY via `reconcile-bind` or `reconcile-abandon`.
- **Normal completion ingestion**: write verbatim full reply (paginating `t3_thread_read` if needed) to `$RAW_FILE` and run `record-result`. If exit 4 (`STALE_CALLBACK=1`), discard silently (zero disk side effects). If `DUPLICATE_NOOP=1`, proceed idempotently.
- **`waiting` / Retry / Takeover**:
  - `waiting`: run `update-slot --state waiting`, surface child `link`, wait.
  - Retry (max 1 automatic retry per slot on `failed` / `completed_invalid`): if prior attempt is non-terminal (`dispatched`/`waiting`), call `task_cancel(taskId)`, record `cancel_requested`, wait for cancellation confirmation (`cancelled`), then `claim-slot` for `attempt + 1`.
  - Cross-thread takeover (requires user confirmation): cancel any known `task_id` slots via `task_cancel`, run `takeover-run --new-owner "$NEW_THREAD_ID" --reason "..."` (increments BOTH `generation` and `owner_generation` and records all unresolved `dispatching`/`needs_reconcile`/`reconciled_untracked`/`cancel_requested` slots in `orphaned_attempts[]`). Never call `t3_thread_interrupt` on subagent threads (top-level only) — surface orphaned child links to the user instead.

---

## 4. Seven-Phase Pipeline (Phases 0–6)

### Phase 0 — Task & PRD (`prd.md`)
1. Check developer identity, `task.py current --source`, Git status, and session authorization. Create task via `task.py create` if authorized and none active.
2. Author or update `<TASK>/prd.md` (background, goals, non-goals, requirements, constraints, compatibility, observable acceptance criteria, genuine open questions). If the task card names the visual gate of T3 Workflow, `prd.md` or the final `design.md` contains exactly one `json visual-gate` block with its viewports, states, themes and the rules for sizes that the design does not show (`references/visual-gate.md` of T3 Workflow, section 3). Record it with `t3-visual-gate.py contract` after the planning commit.
3. Commit Phase 0:
   - First time or unchanged: `bash "$TRI_STATE" commit-phase0 --task "$TASK" [--authorization "..."]`. Add `--routine` at creation only when the coordinator explicitly selects routine review for a bounded ordinary task. Use strict review (the default) when risk is unclear, the user or repo requires it, or a material risk involves data integrity, migration, cross-device persistence, concurrency, authorization or entitlements. Existing strict tasks cannot opt in later. `inspect-task` reports `DESIGN_REVIEW`. A material PRD replacement resets to strict.
   - Track new, retained, changed and intentionally retired business behavior with observable input/output, owner and test coverage in the existing PRD. Resolve gaps for essential old behavior. Reuse module coverage and examine individual old cases only where migration, retirement or uncertainty requires a decision. For each UI removal or redesign, list every layout, pixel or snapshot test of the old UI with its owner, `remove`/`rewrite`/`keep` and a reason (`references/test-scope.md` of T3 Workflow, "Obsolete UI tests"). Carry the list into the final `design.md` and `implement.md`.
   - Material PRD change: `commit-phase0 --task "$TASK" --change-kind material --reason "..."` (state-first atomic tx invalidating downstream, incrementing `generation`, moving old artifacts into unique `superseded-<prd8>-<txid>/`, archiving ledger & resetting counters, recording any open run orphans).
   - Wording-only change: `commit-phase0 --task "$TASK" --change-kind wording --evidence "..."` (preserves historical `reviewed_prd_sha256` and valid Phase 1/2 artifacts; existing `clean_streak == 1`, `converged`, or `user_decision` MUST still be explicitly rebound via `ack-wording-closure --evidence "..."` — which succeeds ONLY if `non_prd_baseline_sha256` and `review-ledger.md` are byte-identical — or re-verified by confirmation review!).

### Phase 1 — True Triple-Blind Parallel Design
1. Refresh DESIGNERS (§3), then `prepare-design --task "$TASK" --slots-json "$DESIGNERS_JSON" --owner "$PARENT_THREAD_ID"` (shuffles slots into `candidate-a/b/c`, snapshots `worktree_fp_start`).
2. Dispatch all designers in parallel using the §3 payload (`references/blind-design-prompt.md`, `role: "design"`, pinned PRD, read-only). Check anonymity before publishing any candidate. On leakage stop and request a clean independent reply. Never edit a candidate.
3. Validate each reply via `record-result` (`validate-candidate.pl`). Retry invalid/failed slots at most once. If still partial (e.g., 2/3 valid), pause for decision (standalone: ask user; orchestrated: escalate via `decision.required` in English): (A) Retry / (B) Proceed with valid candidates (`--degraded-approval`) / (C) Replace failed designer / (D) Abort.
4. Run `commit-phase1 --task "$TASK" [--degraded-approval "..."]` to check `worktree_fp` v3 and atomically publish anonymous `candidates/candidate-*.md` + store `blind_map`.

### Phase 2 — Zero-History Anonymous Blind Judge (2a) & Mechanical Reveal/Assembly (2b)
- **Phase 2a (STRICTLY BLIND — before `reveal-blind-map`)**:
  1. Refresh JUDGE (§3), then `prepare-judge --task "$TASK" --target-json "$JUDGE_JSON" --owner "$PARENT_THREAD_ID"`.
  2. Dispatch one fresh zero-history read-only judge (`role: "review"`) with the §3 payload. By default `blind-role.pl` emits `blind-judge-v3-prompt.md` (split-payload protocol: small strict RFC 8259 JSON metadata with `schema_version: 3`, followed by a standalone delimiter line `<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>` and raw unescaped Markdown for `initial_design_markdown`; pass `--judge-protocol v2` to fall back to single-JSON v2). Preserve the verbatim terminal reply for `record-result`, including whitespace and escapes. No parent technical arbitration, editing, or normalization.
  3. **Targeted format-error retry (avoid blind full-batch discard or model swap)**: when `record-result` rejects a reply (`completed_invalid`) due to a narrow serialization/schema error (e.g., one `fact_checks[k]` missing concrete `file:line`, malformed `trade_offs`, JSON string escaping error, or missing/whitespace-padded/duplicate `<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>` delimiter) while the judge target is healthy, **never hand-edit or normalize the raw reply**. Instead, inspect the exact `ERROR=` line, first claim `attempt + 1` on the **same judge target** via `claim-slot`, then project the fresh prompt via `blind-role.pl` (retaining `--judge-protocol v2` if the batch opted into v2 fallback), and append ONLY a brief anonymous format-only diagnostic note citing the failing field/constraint (never leaking attribution, candidate mappings, prior evaluation substance, or steering technical choices). Only escalate to model swap or user choice if the retry fails again or the failure is substantive (attribution leak, SHA mismatch, or provider outage).
  4. On `completed_forks_pending`, before claiming again, run the §3 generator with the same marker, any previously supplied decisions and `--forks` to read only the verified anonymous questions. Request product choices (orchestrated: pause and escalate the English fork questions/options/trade-offs via `decision.required` to coordinator/dispatcher; standalone: ask via `ask_question` or chat in the user's language). Keep a private, cumulative anonymous array of `{fork_id,chosen_option,user_answer}` through the lock. Use the chosen text or one-based `Option N` label; for **new** answers normalize `user_answer` into concise English before the first projection, while keeping any previously projected/bound entry byte-identical across retries (never rewrite a historical non-English `user_answer` already recorded in an earlier receipt). For every subsequent attempt claim via `claim-slot` first, then pass `--decisions "$DECISIONS_FILE"` to `blind-role.pl` (which also inherits the prior valid attempt's protocol version when `--judge-protocol` is omitted, and accepts repeating `--judge-protocol` across `--forks`/`--verify`). It recovers each question and selected text without forwarding the previous evaluation. Missing answers, attribution or outstanding forks block locking.
  5. On `completed_valid` repeat the §3 projection command with `--verify` and the same decisions file if supplied. Require `VERIFIED=1` and the recorded result SHA. This checks the v2/v3 receipt and the anonymous answers without sending the full envelope to the parent model. Then run `commit-phase2a --task "$TASK"` without `--input`. It rechecks the canonical result, `worktree_fp` v3 and all digests, then performs a one-time lock of `blind-eval.json`, `synthesis-body-locked.md` and `initial-design.md`. The validator renders the anonymous report before reveal. See [receipt and replay](blind-receipts.md) for v3 split payloads, v2/legacy compatibility and recovery.
- **Phase 2b (Attribution Reveal & Mechanical Assembly)**:
  1. Run `reveal-blind-map --task "$TASK"` (unlocked ONLY after `phase2a_locked == true`).
  2. Run `commit-phase2b --task "$TASK" --assemble` to mechanically write `design.md` (byte-identical copy of locked `initial-design.md`) and `research/plans/synthesis.md` (verbatim `synthesis-body-locked.md` + generated `## Attribution Reveal` table). Post-reveal winner/design tampering is rejected (`POST_REVEAL_TAMPER`).

#### Optional local contribution receipts

The state engine sends anonymous design starts and invalidations to the sibling
`t3-workflow` collector when local metrics are enabled. Preserve the same
`T3_MODEL_WORKFLOW` binding throughout a bound task. Standalone use leaves it
unset. Set `T3_WORKFLOW_METRICS=0` to suppress collection in this process.
No collector, an unavailable store or a rejected record leaves the planning
receipt unchanged. An unmatched start means the result is unknown.
A committed transaction can replay its anonymous transition after interruption.
Recovery and Phase 2b retries require collection enabled both at commit and at
replay, with the same standalone or bound scope. A new opt-in never backfills
earlier reveals. Unrecognized effort labels are reported as unknown.

Before removing the committed transaction, the engine preserves pending
transitions as empty markers under the worktree's private Git directory.
A marker names only a scope, anonymous design run and transition. If the
process stops or the collector fails, repeat the original command or run
`inspect-task --task "$TASK"` in the same scope. Each invocation retries up
to 16 pending transitions. The collector deduplicates retries. Successful
delivery removes the markers. An unavailable Git store prevents durable
replay but never blocks planning.

Only a completed Phase 2b with the canonical reveal can send three frozen
dispatch targets, the judge target if recorded, the primary winner index and
counts from locked `cherry_picks`. These targets describe dispatch. Actual
execution and downstream adoption require separate evidence. A retried Phase
2b uses the original design run. Material PRD changes and replacement designs
supersede that run without erasing its blind decision. A pending judge may be
retried against the same design. Aborting a failed or cancelled design closes
its round. Restarting creates a new design run. Degraded or unidentifiable
lineups are ineligible for winner statistics. Never send prompts, answers, mappings or
thread IDs to the collector manually.

For adoption and reporting, Tri-Plan checks the recorded run against the
completed reveal in the original checkout. A missing invalidation alone
cannot establish that the design is current. The check runs read-only,
without replaying pending transactions or sending new run IDs to Insights.

After reveal, obtain the two local lookup keys for a verified follow-up from
the original worktree. Candidate indexes 0, 1 and 2 follow slots a, b and c.
Index 3 denotes the judge. The command prints no model or task text.

```bash
python3 - "$REPO_ROOT" "$TASK" <<'PYTHON'
import hashlib, json, os, pathlib, sys
repo, task = map(os.path.realpath, sys.argv[1:])
phases = json.loads((pathlib.Path(task) / "research/plans/planning-state.json").read_bytes())["phases"]
if phases["2"]["status"] != "completed" or not phases["2"]["phase2a_locked"]:
    raise SystemExit("A completed reveal is required")
case = hashlib.sha256(b"plan\0" + os.fsencode(os.path.relpath(task, repo))).hexdigest()
print(json.dumps(dict(case=case, round=phases["1"]["design_run_id"])))
PYTHON
```

### Phase 3 — Review routing

After assembly verify acceptance coverage against the locked design. Resolve product decisions before proceeding. If a material conflict, missing requirement or higher risk emerges, run `commit-phase0 --task "$TASK" --strict` before activation to require independent review. This is a one-way escalation. For a material change to the requirement use the Phase 0 replacement protocol.

1. Determine next step:
   ```bash
   bash "$TRI_STATE" next-review --task "$TASK"
   ```
   Routes strictly in order: `resume` → `blocked-manual-redesign` → `disposition-required` (Phase 4) → `routine-locked` / `converged` / `user-decided` (Phase 5) → `stop` (Phase 4d, budget or step-back limit) / `step-back` (`reviewCouncil`) → `confirmation-full` (`defaultReviewer`) → `initial-full` (`reviewCouncil`) → `full` (`defaultReviewer`) → `incremental` (`defaultReviewer`, falling back to `full` if previous snapshot is missing/corrupt).
   On `routine-locked` go directly to Phase 5 with the existing locked design. No reviewers are dispatched and no clean rounds, votes or contributions are inferred. This route requires three valid distinct designer targets, a verified judge run without open forks, canonical `commit-phase2b --assemble`, no review activity or pending decisions, and the original PRD, design, candidates and code/rule baseline. Manual judge imports, degraded runs and drift fall back to normal review. Always honor `check-freshness` for missing or invalid artifacts.
   **Use the frozen contract.** A new history pins `review_contract: 2` in review state and each ledger manifest. Every finding includes `resolution_stage` and `reopen_kind` per the review schema. A reported verdict of `findings` may still advance the design clean streak. Only design findings and unresolved disputes count as design blockers. Confirmation, baseline and step-back gates still apply. Manifests with no marker retain the original severity-based gate and accept old reviewer replies, including in-flight batches. Never rewrite historical receipts to opt in.

   **Check review progress before dispatch.** Use `PURPOSE` for routing. On new review histories, `finish-review-round` and `next-review` also report committed rounds, frozen design bytes, and current blocking IDs (new, reopened and repeated from the preceding round). These signals describe the last review even while dispositions are pending or after approval. They never count as clean evidence.
   - `REVIEW_WARNINGS`: `design-growth` flags a repeated issue above twice the first snapshot size with a stalled backlog or unchanged nonzero BLOCKER count. `repeated-blocking` flags consecutive rounds with overlapping blocking IDs and no new blocking class in either. `revision-induced` flags the same class marked `revision_induced` twice consecutively. Examine the revisions in 4a before extending the design. A warning alone never triggers another reviewer.
   - `REVIEW_STOPS`: `round-budget` at five committed rounds including confirmations and structural rounds. Retries, discarded drift and resuming an open round spend no extra rounds. `post-step-back-stall` can stop earlier if the very next round repeats blocking issues, adds no new blocking class and fails to improve (compare BLOCKER count first, then total blocking count). A step-back resets only the dirty counter. Existing histories without `automatic_round_limit` retain the original routing.
2. For a new round refresh reviewers (§3), then run `prepare-review --task "$TASK" --purpose "$PURPOSE" --mode "$MODE" --slots-json "$REVIEWERS_JSON" --owner "$PARENT_THREAD_ID"`.
3. Dispatch reviewer slot(s) in parallel using `references/design-review-prompt.md` (`role: "review"`, read-only, JSON-only reply).
4. Ingest each slot via `record-result` (`parse-design-review.pl` against frozen `ledger-manifest.json` + frozen baseline rule index). Retry invalid/failed slots once; on partial council failure after retry, pause and ask the user (never silently drop or substitute; zero valid reviewers cannot commit).
5. **Council synthesis** (`initial-full` / `step-back`, or single reviewer pass-through):
   - Every merged `findings[]` and `step_back[]` entry MUST include exact 0-based `merged_from: [{ "slot": "<slot-id>", "index": <int> }, ...]` provenance pointing to each contributing canonical slot file, matching `sources[]`, and (whenever merging `>= 2` distinct slots into one entry) a non-empty `merge_rationale`. Deduplicate findings ONLY by code-verified shared root mechanism (max severity `BLOCKER > SHOULD_FIX > OPTIONAL`, union of every source's `location`/`instances` and `evidence`); keep distinct root causes or distinct `step_back[].approach_change` proposals as separate entries even if they share a location or title.
   - Preserve the highest-priority stage (`design` above `implementation` above `advisory`). For an implementation merge copy a contributing `verification` verbatim. The engine collects all distinct source checks, including those merged with a design finding. For a reopened class retain a contributing cause, preferring `revision_induced` when present.
   - If reviewers contradict on the same `Dn` (`verified` vs `reopens`), inspect real code and record a `disputes[]` entry (`resolution: "reopen" | "verified" | "unresolved"` + `code_evidence`). Any `"unresolved"` dispute blocks `clean`!
6. Run `finish-review-round --task "$TASK" [--merged-input "$MERGED_JSON"] [--dismissed-findings "$DISMISSED_JSON"] [--degraded-approval "..."] [--inherit-wording-confirmation]`.
   - Checks mid-round drift across `design.md`, `prd.md`, `worktree_fp` v3, and `review_baseline_sha256` (drifted rounds are discarded without touching ledger/counters).
   - Enforces explicit provenance slot-to-merged binding: single-reviewer rounds enforce exact canonical equivalence with the recorded slot file (`--merged-input` may be omitted; `--dismissed-findings` is disallowed); multi-reviewer council rounds verify every merged `findings[]` and `step_back[]` entry's `merged_from[]` provenance (no duplicate slot in one merged entry, no slot index claimed twice, location/instance/class union preserved, root-cause/approach correspondence and `merge_rationale` on cross-slot merges), verify 100% coverage of every undismissed/undisputed blocking finding and `step_back[]` proposal, verify every `disputes[]` entry against actual recorded slot positions (only `verified`/`unresolved` disputes exempt a reopened blocking finding; `resolution: "reopen"` must preserve `>= severity` and cannot be dismissed), or require explicit `--dismissed-findings` with concrete `code_evidence`.
   - Re-validates merged JSON (`--merged`), counts at most 1 occurrence per class per council round, promotes `recurring` (≥2 rounds in lineage, named by `step-back`, or non-empty `violates_review_md_rule`), renders `review.md`, and atomically commits `review-ledger.md` + `planning-state.json` (on `step-back`, increments `step_backs_done` AND resets `dirty_since_step_back = 0`, setting `step_back_assessment_status = "pending"` even when `findings[]` is empty).

### Phase 4 — Controlled Revision, Codification & Stop Decisions
- **4a (Disposition)**: resolve every open design class and unresolved dispute. Use `adopted`, `rejected` (with repo evidence), or `out-of-scope` (requires a real user decision). Decide ownership, authorization, data integrity, compatibility and failure outcomes before coding. Try deletion, reuse and simplification before adding a mechanism. Replace superseded rules.
  - Under contract 2, the engine automatically records implementation findings as `moved-to-implement` with their reviewed checks. Preserve impact severity. Phase 4 cannot defer a design finding by changing its disposition. Only an explicit `out-of-scope` disposition with the user's decision in `note` can retire a class's checks. Ordinary reopens preserve them.
  - On an existing unversioned history only, manually use `moved-to-implement` when the contract is settled. Record the rule, real entrypoint, scenario and expected outcome in `note`.
  - On warnings, compare the last two revisions with each reopened class's `still_wrong`. If two successive fixes caused new failures in the same class, reassess the approach before another patch. Distinguish new evidence from complexity introduced by the fix.
- **4b (Codify recurring classes)**: each recurring design class (all recurring classes on legacy plans) MUST record `codified: { invariant_id: "I-n", guard_test: "...", review_md_entry?: "..." }`, reference an existing applicable `I-n` in `design.md` or add one if needed, and defer any repo-wide `REVIEW.md` edit to an explicit step in `implement.md` (never edit `REVIEW.md` during planning).
  - Recurring implementation findings use their structured checks. Keep any earlier design guards. Advisory findings alone require no new invariant.
- **4c (Step-back assessment)**: identify the common cause and choose the smallest effective response. Simplify redundant mechanisms, split independently verifiable work, move runtime proof of a settled contract to implementation, or redesign a broken contract. Record the rationale and evidence still needed in disposition notes. Make one coherent revision if the design must change. Obtain user approval before changing scope or external contracts. Pass `--step-back-assessment-done` even if only verification work remains.
- Commit Phase 4 atomically:
  ```bash
  bash "$TRI_STATE" commit-phase4-revision --task "$TASK" --dispositions-json "$DISP_JSON" \
    [--step-back-assessment-done] [--clear-scope-fork]
  ```
  Appends a contiguous entry to `design_revisions[]` so legitimate Phase 4 edits preserve Phase 2 validity while out-of-band edits are caught by `check-freshness`.
- **4d (`stop` handoff)**: present the remaining design decisions, implementation checks and what new evidence another round could supply. Recommend closing with verification obligations when the contract is settled. Request a disposition choice before recording any decision (orchestrated: pause & escalate in English via `decision.required` to coordinator/dispatcher; standalone: ask via `ask_question` or chat in the user's language). Do not dispatch on `stop` or restart planning to reset the counter.
  - **(A)** For `REASON=step-back-limit`, `authorize_extra_step_back` grants one structural round, including that round if both limits apply. For `round-budget` or `post-step-back-stall`, `authorize_extra_review` permits one more routed round bound to the current review count, design, ledger and baseline. Give a specific reason, then rerun `next-review`. Neither choice closes review or resets the total.
  - **(B)** `narrow_scope_and_proceed` (split recurring to follow-up, dispose remaining classes, record bound decision)
  - **(C)** `manual_redesign` (hard blocker across `next-review`, Phase 5, and Phase 6 until PRD material change or `clear-manual-redesign`)
  - **(D)** `dispose_and_close_review` (dispose every remaining class via 4a, record bound decision)
  Record via `record-user-decision --task "$TASK" --choice <enum> --reason "..."`.
- **Autonomous Mode (opt-in only)**: when `/t3-autonomous-mode` is active (`ACTIVE=1`), do NOT stop on Phase 2a `product_forks[]`, `4a`/`4d` scope decisions, `activation_uncertain`, or planning-only approvals — execute the most appropriate recommended option and log all `availableOptions[]` + `riskLevel` via `t3-autonomous-state.sh record-decision`.
- **Standing rules (`ACTIVE=0`)**: a user's standing rule can decide `product-fork` or `planning-only-approval` when T3 Workflow is installed. Follow its `references/standing-rules.md`. In a group, raise the normal `decision.required` pause with `decisionCategory`, `decisionEffects` and `optionActions`. `activation_uncertain`, `4a` and `4d` keep asking the user.

### Phase 5 — Execution Plan & Context Manifests
1. Map the existing PRD acceptance conditions to Red business tests and Blue implementation and unit tests. Name affected legacy behavior and the smallest meaningful verification scope. Generate `<TASK>/implement.md` (ordered verifiable steps, acceptance mapping, AND explicit checklist items for every `moved-to-implement` class with its exact class ID, entrypoint, scenario and expected outcome, every codified `I-n` + guard test, and any applicable `REVIEW.md` codification step).
   - For contract 2 copy every generated `- [ ] D…` line from the final **Implementation checks** section of `review-ledger.md` verbatim into `implement.md`. Preserve all distinct scenarios for the same ID. Place explanations outside the rows. The engine verifies the reviewed checklist against the ledger, state and plan on commit and freshness checks. No test result is inferred.
2. Populate `<TASK>/implement.jsonl` and `<TASK>/check.jsonl` with real spec/research entries (seed-only manifests are rejected).
3. Run `bash "$TRI_STATE" commit-phase5 --task "$TASK"` (runs `task.py validate`, enforces non-seed JSONL existence/validity, verifies codification coverage in `design.md` & `implement.md`, binds live `review_baseline_sha256`).

### Phase 6 — Readiness Gate & Process-Locked Activation
1. Run `bash "$TRI_STATE" commit-phase6-ready --task "$TASK" [--authorization "..."]` (runs full `check-freshness` across Phases 0–5, `design_revisions[]`, live `review_baseline_sha256`, and Phase 5 hard gates).
2. Check session authorization (`.trellis/workflow.md` **Authorization and Completion**):
   - If planning-only or explicit user wait gate is active: deliver the complete plan cleanly (`phases["6"].state == "ready"`).
   - If implementation is already authorized and no open decision remains: activate via:
     ```bash
     bash "$TRI_STATE" activate-task --task "$TASK" --owner "$PARENT_THREAD_ID" --authorization "<scope>"
     ```
     `activate-task` holds `.activation.lock` across the entire lifetime of `task.py start <TASK>`, probes `after_start` hooks from BOTH `.trellis/config.yaml` (fail-closed `unknown` if unreadable/malformed) and `task.json`, detects `[WARN] Hook (failed|timed out|error)` even on exit 0, and verifies the shared postcondition predicate (`activation_id` + `generation` + live `check-freshness` + `task.json.status == "in_progress"` + exact original session task pointer via `task.py current --json` or recorded degraded mode) before recording `activated`.
   - If `ACTIVATION_IN_PROGRESS=1` (exit 5): another starter is alive — do NOT retry.
   - If interrupted in `activating`: run `recover-activation --task "$TASK"` (`unstarted` → `cancel-activating`; partial pointer or hooks `true`/`unknown` → `activation_uncertain`).
   - If `activation_uncertain`: NEVER auto-rerun `task.py start`. Surface full logs/hooks/pointer status (orchestrated: pause & escalate in English via `blocked`/`decision.required` to coordinator/dispatcher; standalone: present to user in user's language); exit ONLY via explicit human-verified `resolve-activation --resolution confirmed_activated|reset_to_ready --evidence "..."` (`confirmed_activated` runs the exact same shared postcondition predicate, so a cleared pointer cannot be bypassed).
3. Only after `phases["6"].state == "activated"` and `check-freshness` passes does implementation hand off to native Trellis implementation steps (or, under `$t3-branch-coordinator` three-stage orchestration, commit `.trellis/` artifacts cleanly as `PLAN_COMMIT_SHA`, persist state in `t3-workflow-state.json`, report back to the coordinator, and end Stage 1 idle so the coordinator can choose whether Stage 2 needs a fresh context).
