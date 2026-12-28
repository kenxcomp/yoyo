# t3-cr-loop Edge Cases & Recovery Reference (On-Demand Only)

Read this file **ONLY** when one of the following rare/cold-path branches triggers during a `t3-cr-loop` run. Normal happy-path rounds stay strictly in `review-protocol.md`. **Orchestrated vs standalone approval routing**: inside a worker under `t3-branch-coordinator` / `t3-branch-dispatcher`, NEVER prompt the user directly via interactive tools — pause and escalate every approval gate below (`0b`, `3c`, `4h`, `4d`, `4r`, `4c`, `5a`) in **English** through the worker `decision.required` / `blocked` incident path (`references/incident.md`) and wait for coordinator resolution. Direct interactive prompts (`ask_question` / localized chat) apply ONLY to standalone human sessions.

---

## Step 0b — First-Run Setup & Project Provider Authorization (`CONFIGURED=0`, `reconfigure`, or `NEEDS_PROVIDER_AUTH=1`)

In standalone mode, use the host interactive prompt tool when available (otherwise offer concise multiple-choice options in plain text in the user's language). In orchestrated mode, pause and escalate via `blocked` / `decision.required` in English to coordinator/dispatcher. Never invent defaults without user confirmation or persist unconfirmed choices.

1. Show live available providers, models, and real effort option values from `orchestrator_capabilities`.
2. **Default single reviewer + effort** (for `incremental`, `confirmation-full`, `post-rebase-confirmation`; pre-recommend available `codex/gpt-6.2-sol` at `reasoningEffort: "medium"`).
3. **Council reviewers** (for `initial-full` and `step-back`; pre-recommend available `antigravity/gemini-4-neon` at `thought_level: "high"`, `claudeAgent/claude-opus-5-5` at `effort: "high"`, `codex/gpt-6.2-sol` at `reasoningEffort: "high"`).
4. **Council effort strategy**: unified effort (strict intersection of allowed values across selected models — never silently clamp) or per-model effort.
5. Persist via `bash "$T3_STATE" config-set --file <tmp.json>` with `authorizedProviders` listing the approved `providerInstanceId`s.

- **If `config-show` exits 3 (`CONFIG_VALID=0`)**: surface every `CONFIG_ERROR=` verbatim and ask the user to reconfigure or specify an available model. Never silently substitute models or clamp effort.
- **If `NEEDS_PROVIDER_AUTH=1`** (repo `.t3-cr-loop.json` selects an unauthorized provider): pause, display effective reviewers + `UNAUTHORIZED_PROVIDERS`, and ask:
  - **(A) Authorize**: `bash "$T3_STATE" config-authorize-provider <id>` and proceed.
  - **(B) Ignore project override**: pass `--ignore-project-config` to `config-show` AND `init --ignore-project-config` (persisted for this branch).
  - **(C) Abort**.

---

## Step 3c (Cold) — Crash Recovery, Retries & Partial Council Failures

- **Slot stuck in `dispatching` (no `taskId` persisted)**: inspect `t3_thread_list(includeSubagents: true)`. If the child exists, record via `record-dispatch`; if identity cannot be confirmed, pause and ask the user — never blindly dispatch a duplicate reviewer.
- **Parent exited after reading a terminal completion before `record-result`**: fetch the child's full final message via `t3_thread_read(threadId: "$CHILD_THREAD_ID", view: "messages")` (paginating `textOffset` if truncated) and call `record-result` idempotently.
- **Stale wakeup**: reject any wakeup whose `taskId` does not match the slot's active `attempt`.
- **`waiting` (pending question/approval)**: record `update-slot --state waiting`, surface the child thread `link` to the user, and wait (never treat as failure).
- **`cancel_requested`**: record `update-slot --state cancel_requested`, wait until `task_cancel` confirms cancellation before any retry.
- **Terminal failure (`failed` / `cancelled` / `interrupted` / `completed_invalid`)**:
  - Record `update-slot --state <failed|cancelled|interrupted>` (non-`record-result` failures). `interrupted` is never `clean`.
  - **1 auto-retry per slot**: if `attempt == 1` and the round was not cancelled (`cancel-round`), claim `attempt=2`, dispatch ONE fresh `delegate_task` with the new `clientRequestId` (for `completed_invalid`, append a brief JSON-only schema reminder), and `record-dispatch`. Never reuse `t3_thread_send`.
- **`finish` stops at the round's policy**: a round whose policy lines in its metadata are incomplete or invalid is refused (exit 2). Do not repair them. Run `cancel-round` and prepare again. A round from before this version has no policy lines and finishes under the old rules.
- **`finish` was interrupted**: run it again with the same arguments. It installs the staged `review.md` and ledger fragment. If a staged file of a round with `RECLASSIFIED` is missing, it stops and keeps `pending.tx` for inspection.
- **Before you install an older engine version**: finish or cancel every open round first, because the older engine does not know the round's policy.
- **Whole-round cancel**: `task_cancel` all running tasks and run `bash "$T3_STATE" cancel-round "$ROUND_DIR" --owner "$PARENT_THREAD_ID"` (disables auto-retry).
- **Partial council failure (`VALID_SLOTS >= 1 && FAILED_SLOTS >= 1` after retry)**: pause for explicit decision (orchestrated: escalate via `decision.required` in English; standalone: ask user directly; "no response" is never consent):
  - **(A) Proceed with valid reviewer(s)**: pass `--partial-approved "<summary>"` to `finish` and list absent models in Step 9b.
  - **(B) Abort**: `cancel-round`, write handoff with `Stop reason: reviewer-partial-failure`, stop.
- **`VALID_SLOTS == 0`**: close active round, write `reviewer-error` handoff (9a), stop.

---

### Review references

- The native pilot requires a trusted local install outside the branch under review. Keep the exact plugin version, batch receipt, historical round directories and ledger available through completion. Verify the child can read the same checkout, common Git directory and plugin. With unknown capabilities or an older install, choose the existing inline path before dispatch. Keep in-flight attempts on their original path.
- A card binds the prepared prompt and ledger to the current worktree, branch, owner, round, slot, attempt and SHA range. A child reads only the verified payload. For incremental rounds it may use the supplied `expand` command for the full ledger. Report cross-cutting concerns to the parent, which reruns `next` to determine scope. Rewritten history, base changes, confirmation and step-back retain their original wider scope.
- A busy lock permits one local reread after the writer completes. For drift or a digest mismatch discard the reference, inspect the original state and use the normal cancellation/replanning path. Never regenerate a reference to bypass a mismatch. Confirm dispatch status before any retry. After a confirmed terminal failure, use Step 3c with a new attempt and card, or the same verified prompt inline if only the shared reader was unavailable. Keep the JSON reminder on invalid-result retries.
- Report generation errors require explicit investigation of the referenced round and full evidence. Use Step 9 from original records if the optional helper is unavailable. For resumed work across parent threads, report each owner's consecutive rounds separately.

## Step 3d (Cold) — Multi-Model Council Synthesis & Provenance

- Keep every raw canonical `result-<slot>-a<k>.json` untouched. Use slot IDs in `sources[]` so later ledger readers can trace provenance without receiving provider names.
- Merge into `$ROUND_DIR/merged-result.json`:
  1. Every merged `findings[]` and `step_back[]` entry MUST include exact 0-based `merged_from: [{ "slot": "<slot-id>", "index": <int> }, ...]`, matching `sources[]`, and (when merging `>= 2` distinct slots) a non-empty `merge_rationale`.
  2. Findings sharing a verified root pattern become one class: highest severity (`P0 > P1 > P2 > P3`), deduplicated union of `instances[]` (preserving every source's `location` and `instances[]`), strongest `pattern`/`fix`/`prevent`, unique non-empty `reopens`. Never collapse two items from the same slot or two unrelated root causes at the same line.
  3. **Divergent findings**: inspect cited code directly; keep valid issues. Dismissing a council blocking finding as false positive requires `--dismissed-findings <json>` with `[{ "slot": "<canonical-slot-id>", "index": <int>, "title": "...", "severity": "...", "code_evidence": "...", "outcome": "false_positive" }]` (disallowed in single-reviewer rounds). Include the original `reopens` if present. Use an explicit zero-based index and `outcome` for attribution. Reserve `false_positive` for a disproved report, `excluded` for a confirmed scope exclusion and `decision` for a product decision. An unclassified omission stays pending. These labels never replace the existing approval or evidence requirements.
  4. Merge `step_back[]` similarly, keeping independent `approach_change` proposals separate even if they share a title. Set `verdict: "clean"` iff merged `findings` is empty.
  5. Never lower a severity in the merge, also not for a finding about tests alone in `ui-light`. `finish` refuses such a merge. It checks the original evidence first and then applies the rule itself (`RECLASSIFIED=`). If all merged reports start `pattern` with the same `[test-only:<kind>]` marker, keep it at the start of the merged `pattern`, and describe only the tests in `merge_rationale`. The engine trusts that marker: remove it if any report observes a fault of the product, because only a fixed list of words contradicts it.

---

## Step 4h — Rule-File Edits Need Human Approval (`VERDICT=needs-human`)

Show `RULE|` lines, `review.md`'s rule-file section, and `git diff <BASE_SHA>...<REVIEWED_HEAD> -- <paths>`. Request explicit approval (orchestrated: escalate via `decision.required` in English; standalone: ask user directly; "no response" is never consent; an agent never approves its own rule edits):
- **(A) Approve**: `bash "$T3_STATE" ack-rules <RULES_FP> --base "$BASE" "<who / why>"` (updates `CLEAN_STREAK=`), then continue with **4a**.
- **(B) Restore rules**: revert removed/rewritten/type-changed rule lines, commit (Step 6), return to Step 3.
- **(C) Stop**: handoff with `Stop reason: rule-edits-declined`.

---

## Step 4d — Any-Round User Scope/Severity Dispute Adjudication (`DISPUTE_FP=`, User-Confirmed or Opt-in Autonomous Mode)

Use this gate at **any** dirty round (Round 1+, single-reviewer or council, `P0`/`P1`/`P2`) when one or more blocking findings clearly fall outside the branch's stated Scope / Non-Goals / Threat Model or demand disproportionate defensive complexity relative to real business risk. **Security floor: in manual mode (`ACTIVE=0`), agents NEVER self-approve, silently drop, or silently downgrade findings — `--user-confirmed` requires an explicit human ruling ("no response" is never consent).** *(Opt-in `/t3-autonomous-mode` ONLY: when `ACTIVE=1`, do NOT stall on risk — run `t3-autonomous-state.sh evaluate-risk` with `category: "cr-4d-scope-adjudication"`, execute the best recommended option passing `--autonomous-session "<SESSION_ID>"` instead of `--user-confirmed`, and log all 3 `availableOptions[]` + `evidence` via `t3-autonomous-state.sh record-decision`.)* With `ACTIVE=0`, a user's standing rule can supply the ruling ([Standing rules](#standing-rules-for-cr-gates)).

The `ui-light` rule for findings about tests alone is not a ruling and needs none: `finish` applies fixed conditions and records the original and the effective severity in the ledger, the verdict and the report. A P2 that it leaves in place takes the normal path, including this gate. Never lower it by hand. A fingerprint from a `ui-light` round is valid only while `ui-light` is the active tier. The refusal names the tier: run `next` and review again.

1. **Business-first presentation (mandatory)**: for each disputed `Cn`, explain in plain product/user language (in **English** when escalating to coordinator/dispatcher; in the user's language only when prompting a human user directly in standalone mode): (a) what real user/business scenario triggers it and realistic probability, (b) why it crosses the stated boundary/threat model or why fix complexity outweighs benefit (with direct `file:line` code evidence), and (c) the three explicit choices:
   - **(1) Exclude as out-of-scope and append to boundary whitelist (`out-of-scope`)**: records `scope-excluded` in `ledger.md` and atomically appends the confirmed boundary (in English) to `$STATE_DIR/scope-whitelist.md` (auto-injected into all subsequent round `prompt.md`s so reviewers stop repeating it).
   - **(2) Downgrade to accepted known risk (`downgrade-to-risk`)**: records `accepted-risk` (user-adjudicated downgrade) in `ledger.md` and reports it transparently in Step 9 / PR body.
   - **(3) Confirm must-fix (`must-fix`)**: records `user-confirmed-must-fix` in `ledger.md` and keeps the finding blocking for Step 5.
2. **Record the ruling** (bound strictly to exact `DISPUTE_FP=` / `NEXT_DISPUTE_FP=`, `HEAD`, `base`, working tree, and reflog; pass exactly one of `--user-confirmed` or `--autonomous-session "<SESSION_ID>"`):
   ```bash
   bash "$T3_STATE" adjudicate-scope "<DISPUTE_FP>" --classes <C1[,C2]> \
     --decision <out-of-scope|downgrade-to-risk|must-fix> \
     (--user-confirmed | --autonomous-session "<SESSION_ID>") \
     --reason "<ruling & business rationale>" \
     --evidence "<file:line code evidence, trigger probability & fix cost>" \
     [--scope-boundary "<authoritative boundary (required for out-of-scope)>"] \
     --base "$BASE"
   ```
3. **Follow `NEXT_ACTION=`**:
   - `converged` (`full` / `step-back` with zero blocking findings left): run `mark-converged` (or `mark-converged --post-rebase` inside PR 8.0) → Step 8.
   - `confirmation-full` (`incremental` with zero blocking findings left): return to Step 3 for 1 `confirmation-full` round (carrying the updated ledger + `scope-whitelist.md`).
   - `needs-human`: proceed to **4h** (`ack-rules`).
   - `accept-risk-4r` (`RISK_PROMPT_MANDATORY=1` for remaining P2-only findings, incl. `post-rebase-confirmation` at branch cycle cap where `STOP_REQUIRED=1` + `STOP_REASON=max-cycles-reached` are also emitted): immediately enter **4r** on untouched `HEAD` (at branch cycle cap, only `(A) accept-risk --all` closes via `--post-rebase`; otherwise route to **4c**).
   - `stop` (`STOP_REQUIRED=1`): enter **4c** on untouched `HEAD`.
   - `fix-remaining` / `fix-must-fix`: fix remaining blocking classes in Step 5 (or enter **4r** if `RISK_ACCEPTABLE=1` is emitted for remaining P2s).

---

## Standing Rules for CR Gates

With `ACTIVE=0`, the user may have approved a CR category in advance. Try it once before escalating or asking:

| Gate | Category | Command |
| --- | --- | --- |
| 4d | `cr-4d-scope-adjudication` | `adjudicate-scope` |
| 4r | `cr-4r-known-risk` | `accept-risk` |
| Late-round P1 appeal | `p1-dispute-or-downgrade` | `downgrade-p1` |
| 4h | `rule-file-edit-4h` | `ack-rules` |

1. Write a dossier with every real option (T3 Workflow `references/standing-rules.md`, sections 1 and 2). The recommended option's action holds the classes, decision, reason, evidence and boundary. State the facts for later reviewers. Do not claim that a person confirmed them.
2. If the recommendation runs the command, call `bash "$T3_STATE" <command> --standing-decision "$DOSSIER_JSON" "<FP>" --base "$BASE"`. The flag comes before the fingerprint, and no other argument is allowed. Then follow `NEXT_ACTION=`.
3. If the recommendation is to fix, keep the P1, restore the rule files or stop, use a `choice` action with `t3-autonomous-state.sh record-standing-decision`. Its receipt never replaces one of the commands above.
4. On success, report `STANDING_AUDIT_ID` in the next English result, or print `STANDING_NOTE` when working directly with the user. On any refusal, continue with the normal gate. After a gate has been escalated, only the user resolves it.

`4c` and `5a` have their own categories (`cr-circuit-breaker-4c`, `ux-interaction-5a`), decided by `choice`, or in a group by the normal pause. A `4c` exit that accepts risk or downgrades a P1 also needs that command under its own category. The cycle limits still apply.

---

## Step 4r — Low-ROI Edge-Case Known-Risk Gate & Late-Round P1 Appeal (`RISK_ACCEPTABLE=1` or `P1_APPEAL_ELIGIBLE=1`)

- **Hard guard**: NEVER enter `accept-risk` when `P0 > 0` or `P1 > 0` (`accept-risk` enforces fail-closed). For out-of-scope or disproportionate `P0`/`P1` findings at any round, use Step **4d** (`adjudicate-scope --user-confirmed`) instead of silent dropping or over-engineering.
- **Mandatory trigger (anti-Zeno rule)**: whenever `RISK_PROMPT_MANDATORY=1` (i.e. `confirmation-full` / `post-rebase-confirmation` finishes dirty with `P0=0 && P1=0 && P2>0` — whether brand-new or reopened old P2 — OR `rounds_in_cycle >= RISK_PROMPT_ROUND`, where `RISK_PROMPT_ROUND=2` across all tiers: `high-risk`, `standard`, and `ui-light`), MUST immediately pause and present 4r instead of silently fixing. Earlier rounds (e.g. Round 1) may still enter 4r for verified low-ROI edge cases; accepting risk on an `incremental` round still requires 1 `confirmation-full` round (never skipped).
- **Late-Round P1 Downgrade Appeal (`P1_APPEAL_ELIGIBLE=1`, strictly `P0=0 && rounds_in_cycle >= 3`, NEVER agent self-approval)**:
  - Only when remaining `P1` finding(s) fail the strict P1 dual bar (e.g. non-breaking display/copy imprecision, platform/OS API limits, or fail-closed zero-wrong-write narrow races), present direct code evidence, realistic trigger probability, and business impact (in English for coordinator/dispatcher escalations; in the user's language in direct standalone mode), and ask explicitly whether to downgrade `P1 → P2` ("no response" is never consent).
  - Upon explicit user confirmation, run:
    `bash "$T3_STATE" downgrade-p1 "<P1_APPEAL_FP>" (--all | --classes <C...>) --base "$BASE" --reason "<code evidence & user confirmation in English>"`
  - If `NEXT_ACTION=accept-risk-4r` (all P1s downgraded), continue immediately below using the newly minted `RISK_FP=` and `RISK_CLASSES=` (which cover all downgraded P1s plus any original P2s). If `NEXT_ACTION=fix-or-downgrade-remaining-p1`, fix or appeal `REMAINING_P1_CLASSES=`.
- **Business-first presentation (mandatory before escalating/asking)**: for EVERY item in `RISK_CLASSES=` (or `P1_APPEAL_CLASSES=`), lead with 1–2 plain business sentences (in **English** when escalating to coordinator/dispatcher; in the user's language only in direct standalone mode) explaining **(1) what real user action triggers it, (2) the worst user-visible outcome, and (3) fix vs accept trade-offs and ROI recommendation** — NEVER dump raw `Cn` IDs or code symbols in place of business explanation — then list `Cn`, `file:line`, and optional **class-scope policy boundary** (`--scope-boundary "<policy>"`, e.g. `"redundant state-transition input returns 422 zero-write"` — prevents reviewers from reopening `Cn` for another sub-rule combination that stays inside that zero-bad-write boundary).
- Ask explicitly ("no response" is never consent; bind strictly to exact `RISK_FP=` or `NEXT_RISK_FP=`; under opt-in `/t3-autonomous-mode` with `ACTIVE=1`, do NOT stop on risk — execute the most appropriate recommended option — `(A) --all`, `(B) --classes <low-roi>` + fix remaining, `(C) 4b` fix all, or `downgrade-p1` / `ack-rules` — passing `--autonomous-session <SESSION_ID>` and logging all `availableOptions[]` via `t3-autonomous-state.sh record-decision`):
  - **(A) Accept all as Accepted Risk**:
    `bash "$T3_STATE" accept-risk "<RISK_FP>" --all --base "$BASE" [--scope-boundary "<policy>"] --reason "<English business impact & user confirmation>"`
    Follow `NEXT_ACTION=`:
    - `converged` (`full` / `step-back`): run `mark-converged` (or `mark-converged --post-rebase` inside PR 8.0) → Step 8.
    - `confirmation-full` (`incremental`): return to Step 3 for 1 `confirmation-full` round (skipping accepted classes within confirmed scope/policy-boundary; MUST reopen `Cn` if new write/corruption paths appear or severity escalates to P0/P1).
    - `needs-human`: proceed to **4h** (`ack-rules`).
  - **(B) Accept selected low-ROI items, fix remaining**: `accept-risk "<RISK_FP>" --classes <C...> --base "$BASE" [--scope-boundary "<policy>"] --reason "..."` (`NEXT_ACTION=fix-remaining`), then fix ONLY `REMAINING_RISK_CLASSES=`. *(Unavailable when `STOP_REQUIRED=1` + `STOP_REASON=max-cycles-reached` on a `post-rebase-confirmation` round at branch cap — editing in place cannot start a 3rd cycle; choose `(A) --all` on untouched `HEAD` to close via `--post-rebase`, or route to Step 4c for Split PR / human takeover.)*
  - **(C) Fix all**: proceed to **4b** *(unless `STOP_REQUIRED=1` + `STOP_REASON=max-cycles-reached`, in which case route to Step 4c — no 3rd cycle)*.

---

## Step 4c — Circuit-Breaker Stop Handoff (`STOP_REQUIRED=1` or `PURPOSE=stop`)

**CRITICAL**: stay on the untouched reviewed `HEAD` and clean tree — do NOT edit/commit in Step 5 / 4s first.
1. Run `bash "$T3_STATE" diagnose --base "$BASE"` and include its full root-cause health table in the handoff and prompt.
2. **HARD BAN on inertial "+1" recommendations**: NEVER recommend "+1 `CR_LOOP_MAX_STEP_BACKS`", "+1 `CR_LOOP_MAX_ROUNDS`", or "+1 `CR_LOOP_MAX_CYCLES`" / starting a 3rd cycle as a default option.
3. **Cross-cycle hard cap (`STOP_REASON=max-cycles-reached`, `CYCLES_IN_BRANCH=<cur>/<max>`)**:
   - Plain `t3-cr-state.sh reset` preserves `cycles_started`/`cycles_completed` and CANNOT bypass `CR_LOOP_MAX_CYCLES`.
   - Even under opt-in `/t3-autonomous-mode` (`ACTIVE=1`), NEVER inertially restart a 3rd review cycle or invoke `reset --ack-split-or-redesign` (which is human-only after an actual PR split or structural redesign, with `--reason "..."` audited in `ledger.md`). Choose only from executable exits reported by `diagnose` (**Split PR / Step 4r close when `RISK_ACCEPTABLE=1` / late-round P1 appeal when `P1_APPEAL_ELIGIBLE=1` / human-takeover handoff**; changing tier never bypasses convergence gates) and log all `availableOptions[]`.
4. Write handoff (in English) with `Stop reason: <STOP_REASON>` and ask for a root-cause exit — **leading with 1–2 plain business sentences per blocking item/option** (what real action triggers it, worst user-visible outcome, and exit trade-offs with recommendation — in **English** for coordinator/dispatcher escalations, or the user's language in direct standalone mode), then listing `Cn` class IDs, `file:line`, and `diagnose` technical details as reference:
   - **(A) Structural redesign / Split PR** (split into smaller PRs with appropriate review tier; human-only `reset --ack-split-or-redesign --reason "..."` if continuing on the same branch after splitting/redesigning)
   - **(B) Accept remaining P2s via Step 4r & converge** *(ONLY when `diagnose --base "$BASE"` prints `RISK_ACCEPTABLE=1`; under opt-in `/t3-autonomous-mode` with `ACTIVE=1`, choose the most appropriate executable exit `(A)`/`(B)`/`(B2)`/`(C)` per `diagnose` without starting a 3rd cycle, and log all `availableOptions[]` via `t3-autonomous-state.sh record-decision`)*
   - **(B2) Downgrade over-graded late-round P1 → P2 & enter Step 4r** *(ONLY when `diagnose --base "$BASE"` prints `P1_APPEAL_ELIGIBLE=1`, strictly `P0=0 && rounds_in_cycle >= 3` with explicit user confirmation via `downgrade-p1`)*
   - **(C) Human takeover / Stop**

---

## Step 5a — Interaction-Logic Guard (ALWAYS ON, No Override)

Any change to gestures/hit targets, modal/dialog/menu/sheet type, keyboard shortcuts/accessibility actions, navigation flow, or default actions (Return / primary button / outside-tap) MUST block and request explicit approval (orchestrated: escalate via `decision.required` in English; standalone: ask user directly): current behavior, proposed change, 2–3 UX-preserving alternatives, and explicit "skip / leave as-is" ("no response" is never consent; under opt-in `/t3-autonomous-mode` with `ACTIVE=1`, execute the most appropriate UX-preserving recommended option and log all `availableOptions[]` via `t3-autonomous-state.sh record-decision`). Record `Interaction decision:` + `Original finding:` trailers (or `User-deferred interaction finding:` + `t3-cr-state.sh note` on skip so it is never re-reported).

---

## Step 9a — Handoff File Schema (Non-Converged Exit)

Write `.cr-loop-handoff-round-<N>.md` at repo root (ignored by `tree-clean`, deleted only on successful Step 8 completion).
- **Shared stop reasons**: `head-drift-during-review`, `reviewer-error`, `reviewer-partial-failure`, `rule-edits-declined`, `step-back-exhausted`, `class-reopen-exhausted`, `max-rounds-reached`, `max-cycles-reached`, `step-back-scope-declined`, `final-verification-failed`, `user-stopped`.
- Include: stop reason, `HEAD`, `START`, counters, `diagnose` summary (on breaker stops), ledger table, active/absent models, and exact resume instructions.
