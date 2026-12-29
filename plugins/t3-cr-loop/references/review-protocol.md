# t3-cr-loop review protocol (v1.4.3)

Authoritative hot-path review loop shared by `t3-cr-loop`, `t3-cr-loop-merge`, and `t3-cr-loop-pr`. Each skill owns only Step 1 (preflight), mode-specific Step 8 actions, and command-specific report lines.

> **On-demand cold-path reference**: read `<PLUGIN_ROOT>/references/edge-cases.md` **ONLY** when triggered by: first-run onboarding (`CONFIGURED=0` / `reconfigure` / `NEEDS_PROVIDER_AUTH=1`), review reference or report failures, async crash/retry/partial failure (`3c`), multi-model council merge (`3d`), rule edits (`4h` `needs-human`), any-round user scope/severity dispute (`4d`), low-ROI P2 known-risk gate (`4r` `RISK_ACCEPTABLE=1`), circuit-breaker stop (`4c` `STOP_REQUIRED=1` / `PURPOSE=stop`), UX interaction edits (`5a`), or non-converged handoff (`9a`).

With local Yoyo metrics enabled, the optional sibling workflow collector records standalone and bound CR rounds automatically. Keep `T3_MODEL_WORKFLOW` exported throughout a bound review, including recovery and adjudication. Do not re-submit the native receipts. Bound hosts still record the distinct [workflow quality events](../../t3-workflow/references/observability.md#quality-events) for decisions, skips and rework. Observation failures never change a gate.

After interruption, retrying the original `record-result` or `finish ROUND_DIR` can restore the corresponding missing observation. After sealing, use `finish ROUND_DIR` to restore eligible terminal slot receipts along with the verdict. Recovery uses the committed receipt and requires metrics enabled both originally and on retry, in the same standalone or bound mode.

For a follow-up, run `bash "$T3_STATE" contribution-id "$ROUND_DIR"` before resetting the branch. Use `CASE`, `ROUND`, `BASE` (the actual `--since` for incremental rounds) and `HEAD`. For a reported issue, select the ledger class (e.g. `C1`) from `FINDINGS`. Preserve these references in the private handoff when needed. Frozen dispatch options show requested effort only. Supply verified execution or impact evidence through the workflow annotation command. Never infer it from current settings or the number of findings.

## Core Design & Security Boundary

1. **Council on high-leverage rounds, single model on fast rounds**: `initial-full` & `step-back` run parallel multi-model council via `delegate_task`; `incremental`, `confirmation-full`, and `post-rebase-confirmation` run the default single reviewer.
2. **Strict JSON class ledger**: findings (`Pattern / Instances / Fix / Prevent`) live in `<git-common-dir>/t3-cr-loop/<branch-key>/ledger.md` (`C1`, `C2`, …).
3. **Anti-loop breakers**: `CR_LOOP_ROUND_CAP=3` dirty rounds or `CR_LOOP_MAX_CLASS_REOPENS=2` reopens of one class → council `step-back` (`CR_LOOP_MAX_STEP_BACKS=1`), hard cycle cap `CR_LOOP_MAX_ROUNDS=8`, and branch-level cross-cycle hard cap `CR_LOOP_MAX_CYCLES=2` (`STOP_REASON=max-cycles-reached`; forbids inertial 3rd-cycle restarts, even under autonomous mode).
4. **Tiered testing (single authoritative policy, hard-enforced by `t3-test-gate.py`)**: `5b` runs minimal focused tests (single primary platform for shared logic), `4s` runs module-boundary tests, and **Step 8 Final Full Verification Gate** unlocks `final-gate` once on converged `HEAD` to run **task-scoped full suites** (Red-team tests + change-affected suites + cross-platform/lint — not unfiltered whole-repo suites unless explicitly configured). Same-SHA duplicate full runs are blocked; unexpected Step 8 failures require explicit root-cause diagnosis (`record-failure-cause`). *Scope boundary*: this is a fail-closed structural engineering guardrail against long-context agent forgetfulness and accidental full-suite runs within T3's `isolation: "shared"` model, not an OS-level security sandbox against an adversarial process with host shell write privileges.
5. **Security boundary (`isolation: "shared"`)**: T3 `delegate_task` is not OS-sandboxed; mitigated by base-pinned rules (`git show <BASE_SHA>:<path>`), host raw-blob rule scan (`4h`), strict JSON validation, and `tree_fp` v2 drift checks (gitignored files, edit-and-revert, git metadata outside `HEAD` reflog, and startup-loaded worktree rules are outside `tree_fp` visibility).
6. **Language & User-Interaction Boundary**: write ALL reviewer prompts, reviewer JSON responses, `ledger.md`, `scope-brief.md`, `scope-whitelist.md`, adjudication/risk `--reason`/`--evidence` notes, commit messages, PR bodies, handoff files, and Step 9 reports strictly in **English**. **Orchestrated vs Standalone Approval Routing**: when running inside an orchestrated worker under `t3-branch-coordinator` / `t3-branch-dispatcher`, NEVER converse directly with the human user or invoke interactive user prompt tools — every approval/decision gate (`0b`, Step `1` base-currency gate, `3c` partial failure, `4d`, `4h`, `4r`, `4c`, `4s` scope change, `5a`, Step `8.3` force-with-lease consent) MUST pause and escalate in **English** via the worker `decision.required` / `blocked` incident channel (`references/incident.md`) and wait for coordinator resolution (preserving host-required approval mechanics). Only direct standalone user invocations prompt the user directly and match the user's language for interactive chat prompts and final chat replies.

---

## Plugin Root & Universal ACP Fallback

Resolve `PLUGIN_ROOT` from the active `SKILL.md` (following symlinks):
```bash
PLUGIN_ROOT=$(cd -- "$(dirname "$(readlink -f -- "<skill-dir>/SKILL.md" 2>/dev/null || perl -MCwd=abs_path -e 'print abs_path(shift)' -- "<skill-dir>/SKILL.md")")/../.." && pwd -P)
T3_STATE="$PLUGIN_ROOT/scripts/t3-cr-state.sh"
T3_DISPATCH="$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh"
```

Whenever ANY required T3 MCP tool (`orchestrator_capabilities`, `delegate_task`, `task_cancel`, `t3_thread_list`, `t3_thread_read`, `pull_request_*`, `link_pull_request`) is absent natively and `T3_ACP_MCP_NODE` is set: for `delegate_task` **ALWAYS** use `bash "$T3_DISPATCH"` (deterministic payload, omits `runtimeMode`, rejects `approval-required`); for other tools use:
```bash
ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'
```
**HARD PROHIBITION**: NEVER substitute `create_threads`/`t3_thread_launch` for `delegate_task`, and NEVER pass `runtimeMode: "approval-required"` (not a read-only sandbox; read-only is enforced by prompt + `tree_fp`). If neither native `delegate_task` nor `T3_ACP_MCP_NODE` is available, STOP.

---

## Step 0 — Capabilities & Configuration

Precedence per role: invocation > panel task/thread/project > `<repo-root>/.t3-cr-loop.json` > panel global > `${T3_CR_LOOP_CONFIG:-$HOME/.config/t3-cr-loop/config.json}`. `reconfigure` changes only the native user settings.

1. Call `orchestrator_capabilities` once per thread (use `search` if a requested model is missing and `omittedModels > 0`), keep providers with `canRunChildTask == true`, save raw JSON to `$CAPS_JSON`.
2. Use the installed panel adapter at `$PLUGIN_ROOT/../t3-workflow/model-settings/panel.py` or `../../model-settings/panel.py` from the **real directory** of `~/.agents/skills/t3-model-settings`. Export `T3_MODEL_WORKFLOW` pointing to the task’s worktree-private workflow state (scope and explicit pins only). Standalone: export `T3_MODEL_THREAD` and `T3_MODEL_TASK` with current thread and stable unique task ID, reusing the panel ID when supplied. Only if the adapter is absent use `bash "$T3_STATE" config-show` with the same arguments after `--`. Never bypass adapter errors.
   ```bash
   python3 "$PANEL" config-show --kind cr --script "$T3_STATE" --repo "$(git rev-parse --show-toplevel)" -- \
     --capabilities "$CAPS_JSON" \
     [--override-model ...] [--override-effort ...] [--override-council ...] [--single ...] [--ignore-project-config]
   ```
   - If `CONFIGURED=0`, `reconfigure`, exit 3 (`CONFIG_VALID=0`), or `NEEDS_PROVIDER_AUTH=1`: read `<PLUGIN_ROOT>/references/edge-cases.md` Step 0b.
   - If `PROJECT_OVERRIDDEN=1` or overrides applied, display resolved effective reviewers before dispatching.

---

## Step 2 — State Setup

```bash
bash "$T3_STATE" init [--tier high-risk|standard|ui-light] [--routine] [--scope-brief "<scope/non-goals/threat-model>" | --scope-brief-file <path>] [--ignore-project-config]
```
Only for **new coordinator tasks explicitly classified as routine**, pass `--routine --tier standard` or `--routine --tier ui-light` at first init. Resume the recorded policy. An existing strict review cannot opt in. High-risk, Critical, standalone and other unqualified work retain the strict path. If a new risk requires escalation, stop and re-evaluate before writing or publishing, then persist `init --tier high-risk` for a required upgrade. Once recorded, an upgrade from routine stays in force even if the original stage environment still specifies a lower tier. Never reset a ledger to change the policy.

Knobs: `CR_LOOP_TIER=high-risk|standard|ui-light` (`high-risk`: `ROUND_CAP=3, MAX_ROUNDS=8`, 4r≥2; `standard`: `2, 6`, 4r≥2; `ui-light`: `2, 4`, 4r≥2), `CR_LOOP_MAX_STEP_BACKS=1`, `CR_LOOP_MAX_CLASS_REOPENS=2`, `CR_LOOP_MAX_CYCLES=2` (`0` disables; plain `reset` preserves branch cycle history; `reset --ack-split-or-redesign --reason "..."` explicitly clears cycle counters with a ledger audit note after PR split or redesign), `CR_LOOP_SKIP_P3=1`, `CR_LOOP_REQUIRE_REBASED=1`, `CR_PR_AUTO_REBASE=1`. To update or clear the persisted review boundary later, run `bash "$T3_STATE" set-scope-brief (--text "..." | --file <path> | --clear)` (or pass `--scope-brief`/`--scope-brief-file` to `prepare`). Any non-empty `scope-brief.md` and user-confirmed `scope-whitelist.md` are automatically injected near the top of every round's `prompt.md`. If `ACTIVE_ROUND=` is printed, resume it in Step 3c first.

**Findings about tests alone** (no production defect):

| Tier | Severity |
|---|---|
| `ui-light` | Always P3. `finish` also lowers a P2 to P3 if the reviewer marked it at the start of `pattern` (`[test-only:<kind>]`) and the facts agree: every location is a tracked test file, no other file is named, and no field hits a fixed list of contradictions (real data, damage, product defects, some interface symptoms, core domains, missing coverage, or a title and pattern that clearly speak of another kind). Without the marker only a few fixed statements qualify, and any other wording stays P2. |
| `standard`, `high-risk` | P3, or P2 if the finding names a core business or data-safety behavior that the tests leave unverified. |

- A test that damages real data or an external system is judged by that damage in every tier.
- The engine trusts the marker and does not judge sentences. A marked finding that describes a product fault in words outside the list is lowered too. Read the lowered findings in the report. Never mark a finding that observes a fault of the product.
- The engine changes no P2 of a round in which any reviewer reported a P0 or P1, dismissed or not.
- If all merged reports carry the marker of the same kind, start the merged `pattern` with that marker too. Without it the finding normally stays P2.
- `finish` prints the changes as `RECLASSIFIED=[...]`, and the ledger and report show both severities. Report them in Step 9. Slot results and `merged-result.json` keep the original.
- `prepare` fixes the tier, `CR_LOOP_SKIP_P3` and the limits for the round, so set them before it. To apply an escalation to an open round, run `cancel-round` and prepare again.
- Clean rounds, convergence and rulings from `ui-light` count only while `ui-light` is the active tier, however another tier was selected (`init --tier`, environment, config, or none). A gate that refuses them names `ui-light`. Evidence of the other tiers counts in every tier. A clean streak grows only over rounds of the same policy.
- After an upgrade from `ui-light`, run `next` for fresh rounds. They continue the review cycle that the `ui-light` evidence had closed, so the upgrade costs no extra cycle. If only the confirmation after a rebase ran in `ui-light`, `next` offers one more `post-rebase-confirmation`, also at the cycle cap. A round that was open during the upgrade keeps the verdict of its own tier.
- Record an upgrade with `init --tier standard|high-risk`. Once a round has used `ui-light`, a lower tier that the stage environment still exports, or that the config sets, no longer applies, and only an explicit `init --tier` can lower it again.
- Use `ui-light` when a small direct or TDD-exempt UI polish task gets a CR loop. Never use it for a change to a database, sync, auth, recurrence, persistence, concurrency or a local API.

---

## Step 3 — Run One Review Round

### 3a. Determine round purpose
```bash
bash "$T3_STATE" next --base "$BASE"
```
| Priority | Condition | `PURPOSE` | `PROFILE` / Action |
|---|---|---|---|
| 1 | Open `active_round_dir` | `resume` | Recover active slots (`3c`) |
| 2 | `--purpose post-rebase-confirmation`, or the recorded or pending confirmation of this `HEAD` does not count in the active tier (after row 3 and pending rule edits) | `post-rebase-confirmation` | `default` (`full`; if `next` also emits `RISK_PROMPT_MANDATORY=1` on untouched `HEAD`, run Step 4r first) |
| 3 | Converged (`CONVERGENCE_RECORDED=1`, `POST_REBASE_READY=1`, or an eligible routine/strict result with `CONVERGENCE_RECORDED=0`) | `converged` | If `POST_REBASE_READY=1`, run `mark-converged --post-rebase --base "$BASE"`; if `CONVERGENCE_RECORDED=0` (ordinary), run `mark-converged --base "$BASE"`; if `CONVERGENCE_RECORDED=1` (incl. `POST_REBASE_CONFIRMED=1`), reuse `CONVERGED_HEAD`/`CONVERGED_BASE_SHA` directly without calling plain `mark-converged`; go to Step 8 |
| 3b | Pending `4h` rule edits | `needs-human` | Read `edge-cases.md` Step 4h |
| 3c | Pending `4r` confirm | `confirmation-full` | `default` (`full`) |
| 3c2 / 3d / 4 | `MAX_CYCLES` / `MAX_ROUNDS` / `ROUND_CAP` / `MAX_CLASS_REOPENS` hit | `step-back` or `stop` | `council` (`step-back`) or read `edge-cases.md` Step 4c (`stop`, incl. `max-cycles-reached`); whenever `next` emits `RISK_PROMPT_MANDATORY=1` on untouched `HEAD` (on either `step-back` or `stop`), run Step 4r first |
| 5 | `clean_streak == 1` | `confirmation-full` | `default` (`full`, convergence check only) |
| 6 | New cycle / base switch / rewritten history | `initial-full` | `council` (`full`; if `next` also emits `RISK_PROMPT_MANDATORY=1` on untouched `HEAD`, run Step 4r first) |
| 7 | `last_reviewed_head == HEAD` | `full` | `default` (`full`; if `next` also emits `RISK_PROMPT_MANDATORY=1` on untouched `HEAD`, run Step 4r first) |
| 8 | `last_reviewed_head` ancestor of `HEAD` | `incremental` | `default` (`SINCE=last_reviewed_head`) |

### 3b. Prepare & dispatch parallel `delegate_task` reviewers
1. **Refresh before every new round**, including post-rebase confirmation. Use `CR_COUNCIL` for initial-full/step-back and `CR_REVIEWER` otherwise. With the Step 0 adapter:
   ```bash
   python3 "$PANEL" batch --repo "$(git rev-parse --show-toplevel)" --id "$BATCH_ID" --roles "$ROLE" \
     --script "$T3_STATE" --capabilities "$CAPS_JSON" -- "${INVOCATION_ARGS[@]}"
   ```
   Use a fresh UUID per round, retaining only explicit invocation overrides and project flags. Derive `SLOTS` (`slot1,slot2,...`) from the returned `targets` array, including a single slot for `--single`. Bind this receipt and batch ID to the round. Claim and dispatch each slot using that same array’s providerInstanceId, model and options. Reuse on retry/recovery. Stop on error and follow Step 0 for authorization/configuration. If the adapter is absent repeat native Step 0 configuration per round.
2. Prepare:
   ```bash
   bash "$T3_STATE" prepare --purpose "$PURPOSE" --mode "$MODE" --base "$BASE" \
     ${SINCE:+--since "$SINCE"} --slots "$SLOTS" --owner "$PARENT_THREAD_ID"
   ```
   Record the returned directory in this run’s ordered `ROUND_DIRS` list alongside its pinned HEAD, base and owner. Include resumed and cancelled rounds once. Choose one transport before claiming any slot and keep it with the batch receipt.
3. Give every initial reviewer the same full diff, acceptance scope and prompt. Do not assign model-specific areas or share peer reports, statistics or hints before all independent results are frozen. Require evidence for each P0/P1, retain every independent reporter and apply no volume or uniqueness quota. Keep existing incremental, confirmation and step-back boundaries. For each slot (in parallel):
   - Claim: `bash "$T3_STATE" claim-slot "$ROUND_DIR" --slot "$SLOT" --attempt "$ATTEMPT" --owner "$PARENT_THREAD_ID" --provider "$PROV" --model "$MODEL" --options-json "$OPTS_JSON"` → capture `CLIENT_REQUEST_ID`.
   - For an **opt-in native shared-checkout pilot** with the same readable Git state and trusted plugin path, run `perl "$PLUGIN_ROOT/scripts/t3-cr-context.pl" card "$ROUND_DIR" "$PARENT_THREAD_ID" "$CLIENT_REQUEST_ID"`. Use its short stdout verbatim as `task`, appending the Step 3c JSON reminder only on an invalid-result retry. Keep the card digest with the slot receipt. Do not also read or send the prompt or ledger. Otherwise use the complete prepared prompt inline for native dispatch. ACP always uses the file below. On stale, invalid or inaccessible evidence stop and follow [reference recovery](edge-cases.md#review-references) and Step 3c.
   - Dispatch via `delegate_task` — allowed fields ONLY (`task`, `target: { providerInstanceId, model, options }`, `role: "review"`, `isolation: "shared"`, `mode: "async"`, `clientRequestId: "$CLIENT_REQUEST_ID"`, optional `title`; **omit `runtimeMode`**, NEVER pass `approval-required` or `create_threads` fields). If `delegate_task` is absent natively, run `bash "$T3_DISPATCH" --provider "$PROV" --model "$MODEL" --options-json "$OPTS_JSON" --role review --isolation shared --mode async --client-request-id "$CLIENT_REQUEST_ID" --task-file "$ROUND_DIR/prompt.md"`. **NEVER** substitute `create_threads`/`t3_thread_launch`.
   - Record: `bash "$T3_STATE" record-dispatch "$ROUND_DIR" --slot "$SLOT" --attempt "$ATTEMPT" --owner "$PARENT_THREAD_ID" --task-id "$TASK_ID" --child-thread-id "$CHILD_THREAD_ID" --child-run-id "$CHILD_RUN_ID"`.
4. Mention launched child threads by verbatim `link`, then **end turn** (follow `next`, never poll).

### 3c–3d. Record results & finish atomically
- On each `completed` wakeup, write verbatim reply to `$RAW_FILE` and run:
  ```bash
  bash "$T3_STATE" record-result "$ROUND_DIR" --slot "$SLOT" --attempt "$ATTEMPT" \
    --owner "$PARENT_THREAD_ID" --task-id "$TASK_ID" --input "$RAW_FILE"
  ```
- On crash recovery, `waiting`, `failed`/`cancelled`/`interrupted`/`completed_invalid` retry, or partial council failure: read `<PLUGIN_ROOT>/references/edge-cases.md` Step 3c.
- When `PENDING_SLOTS=0` (`round-summary "$ROUND_DIR"`):
  - Single valid reviewer: pass `--merged` omitted or canonical equivalent.
  - Multiple valid reviewers (council): read `<PLUGIN_ROOT>/references/edge-cases.md` Step 3d to build `$ROUND_DIR/merged-result.json`.
- Commit round:
  ```bash
  bash "$T3_STATE" finish "$ROUND_DIR" [--merged "$ROUND_DIR/merged-result.json"] \
    [--dismissed-findings "$ROUND_DIR/dismissed.json"] [--partial-approved "<reason>"] [--local-impact "<verified scope and focused test results>"]
  ```
  - Exit 3 (`head-drift`): do NOT classify; write `head-drift-during-review` handoff (`edge-cases.md` 9a) and stop.
  - Exit 5 (`error`): fix merged JSON formatting or retry scan; else `reviewer-error` handoff.
  - `--local-impact` is a Host attestation. Use it only on the first independent incremental recheck after one localized P2/P3 repair commit, with evidence of the changed boundary, closed issue IDs, passing focused checks and unaffected adjacent behavior. Omit for missing coverage, shared or cross-module changes, structural changes, multiple repair rounds, a test-scope gap, unresolved decisions or any uncertainty. A retry of a sealed round reuses its original decision.
  - Exit 0: proceed to Step 4.

---

## Step 4 — Classify and Decide

**Every round, including clean rounds**: inspect original out-of-scope notes and newly separated instances. Fix only introduced or materially amplified defects, requirements of this task, and work essential to current correctness. For every confirmed medium/high issue outside that boundary (including other sites of the same cause and P2s with real medium impact), record evidence, impact and separation reason in the ledger. Group by root, then **ask the user explicitly** whether to create a separate card, link an existing card, or defer. Batch independent choices with the next necessary decision or delivery report. Raise urgent risks immediately. Even in autonomous mode only the user can authorize these cards. Pending means no creation, no new scope and no implicit risk acceptance. Keep unrelated work moving. Deduplicate before creating, record each decision and link, and do not implement the extra task without authorization. Scope disputes and risks affecting current delivery still require the applicable gate below.

- **4a. Clean** (`clean`, or `p3-only` with `CR_LOOP_SKIP_P3=1`):
  - Return to Step 3a without edits. Follow `next --base` and record convergence only when eligible. Keep the mandatory Step 8 gate.
  - Routine eligibility requires a complete initial full council (at least two valid reviewers) with no blockers, unresolved rules, partial or dismissed reports, or a verified local incremental result as above. Other ordinary reviews need consecutive clean rounds with full confirmation. Never count an omitted round as clean.
- **4h (`VERDICT=needs-human`)**: read `edge-cases.md` Step 4h.
- **4d (Any-round Scope/Severity Dispute & Diff-Bloat Guard)**:
  - If `DIFF_BLOAT_WARNING=1` (branch diff grew `>= 1.5x` and `+200` lines vs Round 1 baseline): pause and check whether fixes are ratcheting into speculative over-defense for out-of-scope concerns before writing more code.
  - At **any** dirty round (single-reviewer or council, `P0`/`P1`/`P2`), if a blocking finding clearly crosses the branch's stated Scope/Non-Goals/Threat Model or demands disproportionate complexity, read `edge-cases.md` Step 4d and escalate for explicit adjudication via `adjudicate-scope --user-confirmed` (orchestrated: via `decision.required` in English to coordinator/dispatcher; standalone: ask user directly; manual mode strictly forbids silent agent self-approval). *(Opt-in `/t3-autonomous-mode` ONLY: when `ACTIVE=1`, run `t3-autonomous-state.sh evaluate-risk` with category `cr-4d-scope-adjudication`, execute the best recommended option via `adjudicate-scope --autonomous-session <SESSION_ID>`, and log all 3 `availableOptions[]` via `t3-autonomous-state.sh record-decision`.)* With `ACTIVE=0`, a user's standing rule may supply the ruling through `--standing-decision`; see *Standing Rules for CR Gates* in `edge-cases.md`. The same applies to `4r`, `4h` and the P1 appeal.
- **4r (`RISK_ACCEPTABLE=1` — mandatory when `RISK_PROMPT_MANDATORY=1` — OR `P1_APPEAL_ELIGIBLE=1` late-round P1 appeal)**: read `edge-cases.md` Step 4r (lead every item with plain-language business trigger, worst user-visible impact & trade-offs before `Cn`/`file:line` — in English for coordinator/dispatcher escalations, or the user's language in direct standalone mode). *(Opt-in `/t3-autonomous-mode` ONLY: when `ACTIVE=1`, do NOT stop on risk — execute the most appropriate recommended option across `4r`/`4c`/`4h`/`5a`/`downgrade-p1`, passing `--autonomous-session <SESSION_ID>` to `accept-risk`/`downgrade-p1`/`ack-rules` and logging all `availableOptions[]` via `t3-autonomous-state.sh record-decision`.)*
- **4c (`STOP_REQUIRED=1` or `PURPOSE=stop`)**: **CHECK BEFORE ANY CODE EDITS** — stay on reviewed `HEAD` and read `edge-cases.md` Step 4c (lead with plain-language business trigger/impact/exit trade-offs before `Cn`/`file:line` & `diagnose` — in English for coordinator/dispatcher escalations, or the user's language in direct standalone mode).
- **4b. Dirty** (`STOP_REQUIRED=0`): follow **4s** if `MODE == step-back`, else **Step 5**.
- **4s. Step-back** (replaces Step 5 for one round):
  1. Note step-back assessment for recurring / `STEP_BACK_REOPEN_BREACHED=` classes via `bash "$T3_STATE" note "..."`. For `STEP_BACK_REOPEN_BREACHED`, per-callsite `guard` patches are **FORBIDDEN** — address the shared cause within scope and protect the invariant (`5c`).
  2. Obtain approval first if crossing branch scope / public contract (orchestrated: escalate via `decision.required` in English; standalone: ask user directly); run `5a` if UX changes.
  3. Apply the smallest in-scope root fix with `5c` prevention, run **module-boundary affected tests** (include affected callers and retained behavior) and **require green pass before committing** (fix failure first or stop with handoff), commit with a type matching the actual change, return to Step 3.

---

## Step 5–7 — Fix, Commit & Loop

Process classes in order `P0 > P1 > P2 > P3`:
- **5a. Interaction-logic guard (ALWAYS ON)**: if any fix changes gestures, modals/menus/sheets, shortcuts/accessibility, navigation, or default actions, read `edge-cases.md` Step 5a and obtain approval BEFORE editing (orchestrated: escalate via `decision.required` in English; standalone: ask user directly).
- **5b. Fix the in-scope class and run focused tests**: check related sites, address necessary instances and verify regression coverage. Select failures plus unit checks, affected business cases, callers and adjacent paths from the actual diff. If the diff removes or redesigns UI, check that layout, pixel and snapshot tests of the old UI are removed or rewritten and that tests of surviving behavior remain. Expand to the relevant module boundary if impact is unclear, **requiring green pass before committing** (fix failure first or stop with handoff):
  - **Single primary platform default**: when edits touch only shared/platform-agnostic logic, run focused tests on one primary dev platform — skip full task suites, cross-platform simulators, full builds, and repo-wide lint until Step 8.
  - **Platform-specific edit exception**: if a platform-specific file changed, run the focused test/build for that touched platform target.
- **5c. Codify at source** (mandatory for `step-back` and for a `RECURRING=` class that still blocks; a recurring P3 is history only): prefer a behavior regression or existing type/lint protection. Add a source guard only for a concrete architectural constraint that these cannot enforce. Record the evidence in `Prevention:` and `t3-cr-state.sh note`. Never edit `~/.claude/**` or `~/.codex/**`.
- **6–7. Commit & loop** (one commit per dirty round, never `--no-verify`):
  ```text
  fix(<scope>): review round N (<purpose>) — <short summary>
  C4 [P1] <class title> — fixed <k> instances (<files>)
  Prevention: <artifact> (C4)
  Regression: <test names>
  ```
  Run `bash "$T3_STATE" note "<Cn> fixed in <short-sha> (<k> instances)"` and loop to Step 3.

---

## Step 8 (Shared) — Final Full Verification Gate (Single Authoritative Definition)

Executed **once** on the final converged `LAST_REVIEWED_HEAD` before stopping (`t3-cr-loop`), merging (`t3-cr-loop-merge`), or pushing/opening PR (`t3-cr-loop-pr`, after Step 8.0 rebase/confirmation):

1. **Pre-gate lock**: run `bash "$T3_STATE" verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD" --allow-superseded-run` (verifies clean working tree, `HEAD == LAST_REVIEWED_HEAD`, recorded convergence, no unresolved final-gate failure diagnosis, and range-scoped `git diff --check "$REVIEWED_BASE_SHA...$LAST_REVIEWED_HEAD"`). Must exit 0 (`FINAL_GATE_OK=1`). `SUPERSEDED_RUN=<runId>` reports a managed run of an older commit, which `unlock-final` ends by itself. Use this option only here: every other call, also before a push or merge, blocks on any active run. When bound to `t3-workflow-state.json`, unlock the single-use `final-gate` lease via `python3 -B "$PLUGIN_ROOT/../t3-workflow/scripts/t3-test-gate.py" unlock-final --purpose stage3-final --base "$REVIEWED_BASE_SHA" --reason "CR converged on $LAST_REVIEWED_HEAD"` (skip if exact-SHA reuse already applies).
2. **Task-scoped full verification** (strictly read-only against committed `LAST_REVIEWED_HEAD`; write build/test outputs outside tracked paths; zero edit-and-revert; execute via `t3-test-gate.py run -- <cmd>` when workflow state exists):
   - Run complete **task-affected** test suite(s) (all current Red cases, affected historical business behavior, required unit checks and affected module suites), required cross-platform tests/builds (an archive or Release build runs under the same lease and is no test evidence), and project-mandated lint/static checks (unfiltered whole-repo suites stay blocked unless explicitly authorized).
   - **Zero-edit exact-SHA reuse**: if zero commits were added since `START` (no fixes, no rebase) AND all required suites, cross-platform targets/builds, and lint already passed on this exact clean `HEAD` immediately before `/t3-cr-loop`, you may cite that evidence instead of re-running (the test gate also hard-blocks duplicate full runs on the same `HEAD`).
3. **Post-gate lock**: re-run `bash "$T3_STATE" verify-final-gate --base "$REVIEWED_BASE_SHA" --head "$LAST_REVIEWED_HEAD"` (adding `--require-verified` when `t3-workflow-state.json` is active to prove final-gate runs completed on `LAST_REVIEWED_HEAD` without unverified post-failure gaps) (`FINAL_GATE_OK=1`).
4. **Failure / drift handling (closed-loop invariant)**:
   - **Unexpected Step 8 failure diagnosis (mandatory)**: because prior focused tests passed, any non-zero exit in Step 8 automatically revokes the `final-gate` lease and requires recording the explicit root cause via `t3-test-gate.py record-failure-cause --category <focused-scope-gap|cross-module-regression|red-spec-mismatch|flaky-or-env|stale-fixture-or-state> --summary "..." --prevention "..."` before re-unlocking or delivering.
   - **Code/test fix required**: NEVER edit code and claim convergence/merge/push. Fix (respecting `5a`/`5c`), verify green with focused tests, commit cleanly (code-defect diagnosis hard-blocks same-HEAD re-unlock), keep any persisted PR Step 8.0 lease state, and **return to Step 3** (`next` automatically invalidates prior convergence and requires re-convergence on the new `HEAD`).
   - **Environment / infra failure (no code edit)**: NEVER fake pass; keep any persisted Step 8.0 lease state and handoffs, write handoff with `Stop reason: final-verification-failed` (`edge-cases.md` 9a), and stop/defer.
   - **Post-gate dirty tree / input drift**: pass is INVALID — remove unintended generated outputs until clean and re-run affected checks on clean `LAST_REVIEWED_HEAD` (or commit intentional fixes and return to Step 3).

---

## Step 9 — Final Report (Always)

For non-converged handoffs, read `edge-cases.md` Step 9a. Before leaving the feature checkout, use `perl "$PLUGIN_ROOT/scripts/t3-cr-report.pl" "$PARENT_THREAD_ID" "${ROUND_DIRS[@]}"` once per owner’s consecutive rounds. Save the index digest with the report. If no round ran, cite the reused evidence or the stop reason. If the optional helper is absent, use the original records. Investigate evidence mismatches via [reference recovery](edge-cases.md#review-references). Cite the index and outcome for routine updates. Expand failures, ambiguity, requests for detail and missing evidence from original records. The report never determines convergence, risk approval or test results. Always cover the following in Step 9.
- **Rounds & Models**: rounds by purpose/mode + participating/absent models.
- **Classes**: new, reopened, recurring, codified artifacts, out-of-scope.
- **Separate cards**: include outstanding user choices, decisions and confirmed references by root. Never infer creation or acceptance.
- **Accepted / Known Risks & User Adjudications**: 4r-accepted `Cn` classes and any `4d` user-adjudicated `scope-excluded` / `downgrade-to-risk` / `must-fix` rulings (boundary, trigger, business impact, reason — in English for agent/PR records) or `none`.
- **Tests (two tiers)**:
  - **Intermediate rounds (focused / module-boundary)**: per-round commands & results (or `none`).
  - **Final converged gate (full scope on `<LAST_REVIEWED_HEAD>`)**: full suites, cross-platform tests/builds, lint, `verify-final-gate` result (or exact-SHA reuse note when `HEAD == START`).
- **Commits**: `git log --oneline $START..HEAD`.
- **Confirmation / Stop reason**: exact convergence basis on `<sha>` (2 clean rounds vs 4r accepted risks) or stop reason + handoff path.
- **Business-impact summary (English, required)**: observable business changes → 3–8 concise English lines (overview + per-commit `"old behavior → new behavior"`); pure refactor → literal `No business-logic impact`; treat ambiguous cases as observable business changes. (When presenting directly to a human user in standalone mode, or when `t3-branch-coordinator` relays this summary, present it in the user's language.)
