---
name: t3-tdd-adversarial
description: Run a contract-first, process-isolated Red/Blue adversarial TDD workflow in T3 Code. The host thread verifies planning activation, freezes an executable contract, delegates implementation and unit tests (Blue) and independent business integration tests (Red) in parallel worktrees, enforces audited net-patch allowlist gates, verifies per-ID red-to-green proof, triages failures serially, and hands off clean green code to /t3-cr-loop with pre-push SHA verification.
---

# T3 Red/Blue Adversarial TDD

Execute contract-first, process-isolated adversarial TDD on a task branch, handing off calibrated green code to `/t3-cr-loop` with worktree-private persistent state.

> **Plugin Root & On-Demand Reference**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`WORKFLOW_STATE="$PLUGIN_ROOT/scripts/t3-workflow-state.sh"`, `WORKFLOW_DISPATCH="$PLUGIN_ROOT/scripts/t3-delegate-dispatch.sh"`). Read `<PLUGIN_ROOT>/references/tdd-recovery-and-edge-cases.md` **ONLY** when triggered by: (A) mid-flight shared-manifest change, (B) Step 3 crash resume, (C) Step 4 test failures / Arbiter, (D) Step 5.2 `compute-red-tree` mismatch replay, or (E) Step 5.3–5.4 rebase remapping / PR-diff coverage / `gh` fallback.

## Model Roles, Dispatch Guardrail & ACP Fallback

Use `export T3_MODEL_WORKFLOW="$(git rev-parse --git-dir)/t3-workflow-state.json"` once the card exists, including after fresh context. For standalone initialization run `python3 "$PLUGIN_ROOT/model-settings/panel.py" batch --thread "$CURRENT_THREAD_ID" --task "$MODEL_TASK_ID" --roles HOST --id "$BATCH_ID" --capabilities "$CAPS_JSON"` with a unique task ID (reuse the pending panel ID) and optional `--override FILE` containing only explicit pins. Store its `modelConfig` with only explicit pins under `_routing.pins`. Never change the active host mid-turn.

Before each new delegate batch run `python3 "$PLUGIN_ROOT/model-settings/panel.py" batch --repo "$PWD" --workflow "$T3_MODEL_WORKFLOW" --id "$BATCH_ID" --roles "$ROLES" --capabilities "$CAPS_JSON"`. Use a fresh UUID per batch and the current thread's capabilities. Resolve `BLUE,RED` together at Step 2. Each new serial fix, fixture repair, arbitration or delegated replay resolves its own `BLUE`, `RED` or `ARBITER` batch. Add `--complex` for logic/concurrency/typing to use RED_LOGIC unless RED is explicitly pinned. Use each returned target's providerInstanceId, driverKind, model and options, record the receipt, and reuse the same ID for transport retries only. On failure stop before dispatch.

Resolve explicit pins, inherited choices and defaults through the panel adapter. Verify live via `orchestrator_capabilities`. Never silently swap. ARBITER is read-only and only for Round 2 deadlock.

- **HARD DISPATCH GUARDRAIL**: **NEVER** substitute `create_threads` or `t3_thread_launch` for `delegate_task` (Blue, Red, Arbiter, or CR fixes), and **NEVER** pass `runtimeMode: "approval-required"` (not a read-only sandbox — omit `runtimeMode` to inherit parent mode). Allowed `delegate_task` fields ONLY: `task`, `target`, `title`, `role` (`implementation|research|review|design|test|general`), `isolation` (`shared|worktree`), `mode` (`async|sync`), `clientRequestId`.
- **Tiered testing**: Run tests via `python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" run -- <cmd>` or installed PreToolUse hooks. Child delegates remain focused-only. In Stage 2 the Host uses focused verification by default. Only an explicit independent project acceptance requirement warrants a Host `stage2-final` lease after delegates settle ([scope and reuse](../../references/test-scope.md)). Otherwise reserve task-full for convergence. Archives, exports and Release builds are heavy: they wait for the same final gate, never run in a child delegate, and their pass is no test evidence. If final verification fails unexpectedly, diagnose via `t3-test-gate.py record-failure-cause` before re-unlocking or delivering.
- **Universal ACP Fallback**: if `delegate_task` is absent natively and `T3_ACP_MCP_NODE` is set, **ALWAYS** dispatch via `bash "$WORKFLOW_DISPATCH"` (never hand-assemble JSON); for other missing T3 MCP tools (`orchestrator_capabilities`, `task_cancel`, `task_status`, `t3_thread_send`, `t3_thread_read`, `t3_pending_request`, `pull_request_*`), invoke `ELECTRON_RUN_AS_NODE=1 "$T3_ACP_MCP_NODE" ${T3_ACP_MCP_ENTRYPOINT:+"$T3_ACP_MCP_ENTRYPOINT"} acp-mcp-call <tool_name> '<json>'`. If neither native `delegate_task` nor `T3_ACP_MCP_NODE` exists, **STOP**.

When local collection is enabled, the host records actual test runs, reuse, skips and fix cycles once per event via [quality events](../../references/observability.md#quality-events). Preserve unknowns when records are missing. Observation failures never change the verification gate.

## Persistent Worktree-Private State (`t3-workflow-state.sh`) & Common Bootstrap

Persist ALL runtime state (`taskMeta`, `mergeState`, `planCalibration`, `crState`, `ownership`: `allDelegates[]`, `replaySlots[]`, `simulators[]` keyed by `(hostId, udid)` with `"local"` for local simulators, `buildOutputs[]`) at `$(git rev-parse --git-dir)/t3-workflow-state.json` (outside working tree; invisible to `git status` & `tree-clean`).

1. If the handoff names a standing audit ID that this stage has not checked yet, first run `python3 -B "$PLUGIN_ROOT/scripts/t3-standing.py" advance-check --audit-id <SA-ID>`, before any state write below. Require this worktree and transition `stage-1-to-2` in the reply. On failure stop and request a new decision. Then run `bash "$WORKFLOW_STATE" path`.
2. If `EXISTS=0`: run `bash "$WORKFLOW_STATE" init` with `stage: "stage2-implementing"` and `taskMeta` (`targetBranch`, `baseRef`, `expectedBaseSha`, `hasTrellis`, `taskDir`/`planDocRef`, `planCommitSha`, `workflowTier`, `implementationAuthorized: true`, `publishAuthorized`, `modelConfig`, `testCommand`, `expectedTestIds`).
3. If `EXISTS=1`: run `bash "$WORKFLOW_STATE" show --summary`, verify worktree/branch match:
   - If `IMPLEMENTATION_AUTHORIZED=0` (taking over planning-only state): ONLY after confirming explicit user authorization and plan freshness below, patch `implementationAuthorized: true`, `workflowTier: "tdd"`, plan refs, `testCommand`, `expectedTestIds`, and `stage: "stage2-implementing"`.
   - Else: patch `stage: "stage2-implementing"` (and `testCommand`/`expectedTestIds` when finalized).
   - Run `bash "$WORKFLOW_STATE" check-stage-ready --for stage2` and require `READY=1` before Step 1.
4. **Single-track (TDD-exempt) rule**: [UI polish](../../references/test-scope.md#tests-by-risk-class) or tightly coupled exploratory refactoring with no contract seam may document `tddExemptReason` and use `workflowTier: "single-track"`, still persisting `planDocRef`/`taskDir`, `testCommand`, `expectedTestIds`, `simulators[]`, `buildOutputs[]`, and Step 5.2.5 `record-calibration`. UI polish runs no mutation cycle and records its real-app evidence in `verifiedTests`. The UI polish exemption never covers a core domain part of the change.

## Applicability & Authorization Gate (Mandatory Before Any Edit)

Confirm explicit **implementation authorization** on every entry path:
- **Trellis + `/t3-tri-plan`**: active task matches `<TASK>`, `check-freshness` returns `FRESH=1`, `PHASE6_STATE=activated`, `NEXT_STAGE=done`; load `{design,implement}.md` + `{implement,check}.jsonl`.
- **Trellis direct / Non-Trellis**: explicit implementation authorization + approved written design & acceptance plan.

---

## Step 1 — Freeze behavior, executable baseline and ownership

On the verified task branch (never `<TARGET_BRANCH>`):
1. Check `git status --porcelain=v1 --untracked-files=all --ignore-submodules=none` (preserve unrelated changes; commit authorized `.trellis/` planning files in their own commit first).
2. Reuse the approved acceptance list. Distinguish new or changed outcomes from retained behavior and intentional retirements. Identify affected consumers, runnable checks and owners. Only conflicting or uncovered legacy cases need individual triage. Never drop behavior because an old implementation disappeared. Resolve high-impact gaps before editing. Give each entry of the plan's [obsolete UI tests](../../references/test-scope.md#obsolete-ui-tests) to its owner's file list with its disposition: `remove` and `rewrite` entries change in this change, `keep` entries stay and still pass.
3. For existing behavior use the last runnable pre-fix commit. Only introduce compilable non-crashing stubs for missing interfaces. Host owns shared wiring and manifests. Verify compilation and commit any necessary setup separately. Record the clean CONTRACT_SHA, PRE_MERGE_HEAD and HOST_COMMON_DIR. Keep the old behavior baseline separate from stub failures.
4. Freeze disjoint literal file lists for Blue implementation + unit tests and Red integration + fixtures ([audit format](../../references/test-scope.md)). Omitted paths stay frozen. Host coordinates mixed files. For manifest changes see recovery A. Follow the project runner and the [impact selection rules](../../references/test-scope.md) throughout.
5. Right after you start an exclusive local resource (a port, a lockfile, a simulator), register it from the task worktree with `python3 -B "$PLUGIN_ROOT/scripts/t3-peer-inquiry.py" register --kind KIND --id ID --lifetime task|keep` ([peer inquiry](../../references/peer-inquiry.md), section 5). Use `task` when it ends with this task and `keep` with a `--reason` when a person still needs it. If somebody else holds it, pause through [incident](../../references/incident.md) and never stop their process. Put the same line into each delegate brief that may start one.

---

## Step 2 — Parallel Red/Blue Delegation (`isolation: "worktree"`)

For protocol tasks use `python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" project --role blue` or `--role red` on the HOST after freezing the contract. Supply only that projection, the role-specific allowlist, approved contract materials and instructions below. Do not forward the workflow file, peer reasoning, model routing or unrelated history. Both roles read their own contract sources independently.

Generate unique `clientRequestId` per slot, run `python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py" mark-delegate --role <role> --client-request-id <id>` before native `isolation: "worktree"` dispatch (ACP fallback does this automatically), launch Blue & Red in parallel (`isolation: "worktree"`, `mode: "async"`), and register both via `upsert-delegate`. Follow `next` (never poll; retry unconfirmed transport error with exact original `clientRequestId`).

> **Process blindness & language boundary**: local `isolation: "worktree"` shares Git objects/permissions; both briefs MUST instruct reading ONLY own worktree + frozen/brief materials and never inspecting sibling worktrees/refs. All participants obey repo test-runner lock rules. Write all Red/Blue/Arbiter briefs, contract notes, commit messages, calibration notes, and agent reports strictly in **English**; under orchestrated mode only the coordinator communicates with the user.

- **Blue Brief (`role: "implementation"`, `BLUE`)**: implement business logic and unit-test meaningful implementation boundaries in Blue-owned files. Never edit Red assertions. Compile and run affected unit tests. Return test results with the commit; commit cleanly; return `worktreePath`, `branch`, `headSha`, `changedFiles`, summary.
- **Red Brief (`role: "test"`, `RED`)**: own business integration tests and necessary interaction scenarios. Test observable inputs/outputs, including retained behavior. Avoid private structure assertions. Verify each new or changed expected ID fails for its intended assertion on the pre-fix baseline. Report preserved cases separately (pass before and after). Skips and build failures prove nothing; commit cleanly; return `worktreePath`, `branch`, `headSha`, `changedFiles`, `testCommand`, `expectedTestIds`, per-ID Red summary.

---

## Step 3 — Audit patches and verify behavior

Do not run a generic pre-merge LLM review here. Persist every update (`mergeState`, `allDelegates[]`, `activeMergeIntent`, `lastRedInputTree`/`lastRedInputPaths`) via `t3-workflow-state.sh`. (If resuming after a crash, read `tdd-recovery-and-edge-cases.md` Section B first.)

1. **Authoritative identity & net-diff audit**: confirm clean host tree; verify each slot's terminal state, authoritative `worktreePath`/`branch` via `task_status`/`t3_thread_read`, canonical common-dir match, `HEAD == RED_SHA/BLUE_SHA`, and `merge-base == CONTRACT_SHA`. Use `t3-flow.py audit-patch` per slot per test-scope.md. Audit exact two-dot net diffs (`git diff --name-status -z --no-renames "$CONTRACT_SHA" "$SHA"`) strictly against Red/Blue allowlists. Apply ONLY the single net patch (`git diff --binary "$CONTRACT_SHA" "$SHA" | git apply --check` then `--index`).
2. **Apply Red first → confirm per-ID Red light**: record `activeMergeIntent`, apply & commit, verify post-commit diff strictly in Red allowlist + clean tree, record `POST_RED_HEAD`, clear `activeMergeIntent`, reuse only verified equivalent Red evidence as described in test-scope.md. Otherwise run the exact command and confirm expected failures. Record the evidence source, contract/test paths and `lastRedInputTree` for Step 5.2.
3. **Apply Blue second → verify per-ID Green light**: record `activeMergeIntent`, apply & commit, verify post-commit diff strictly in Blue allowlist + clean tree, record `POST_BLUE_HEAD`, clear `activeMergeIntent`, run the same expected IDs, directly affected retained behavior and a build check. Verify applicable unit evidence. Never represent a missing ID as passing.

---

## Step 4 — Serial Failure Triage (Max 3 Logic Rounds)

Proceed to Step 5 when all expected IDs, affected retained cases and required unit checks pass and no transfer remains unresolved. Otherwise read `<PLUGIN_ROOT>/references/tdd-recovery-and-edge-cases.md` Section C (classify env vs Blue vs Red vs spec change; strict host audit before re-running tests; optional read-only `ARBITER` after Round 2 deadlock).

---

## Step 5 — Replay, Plan Calibration Gate, Stage 2→3 Handoff, CR & Delivery

1. **Host checklist**: finish remaining host-owned items from `<TASK>/implement.md` and commit cleanly.
2. **Contract-stub replay check**: run `bash "$WORKFLOW_STATE" compute-red-tree --paths ...` and compare with `mergeState.lastRedInputTree`. If different, read `tdd-recovery-and-edge-cases.md` Section D and run the isolated replay helper.
2.5. **Implementation-vs-Plan Calibration Gate (Mandatory BEFORE `/t3-cr-loop` for BOTH TDD & single-track)**:
   - Compare committed code & tests at `HEAD` item-by-item against the locked Plan once (requirements, invariants, boundaries, non-goals). On refresh verify the actual delta and affected obligations, then rebind all still-valid evidence. Do not close with unassigned or unresolved transfers. Check each obsolete UI test against its disposition. Record non-breaking refinements in `minorAdjustments[]` (`passed-with-notes`); **if any substantive behavioral/contract/scope deviation exists, record `blocked-replan-required` and STOP** (under opt-in `/t3-autonomous-mode` with `ACTIVE=1`, execute the most appropriate recommended resolution and log all `availableOptions[]` via `t3-autonomous-state.sh record-decision`; with `ACTIVE=0` a user's standing rule for `plan-replan-required` may decide it, per [standing-rules.md](../../references/standing-rules.md)).
   - Persist via `bash "$WORKFLOW_STATE" record-calibration` (clean tree, `implementedSha == HEAD`) and require `bash "$WORKFLOW_STATE" check-stage-ready --for stage3` → `READY=1`.
   - **Stage 2 → Stage 3 boundary**: on a versioned request, use only its `result` command and selected channel, then end this turn. For legacy tasks under `t3-branch-coordinator`, report `IMPLEMENTED_SHA`, calibration summary, `STATE_FILE`, and `READY=1` via `t3_thread_send(mode: "queue")` and **END TURN** (coordinator chooses context at handoff). Standalone: retain context unless recovery requires rebuilding, then resume at Step 5.3.
3. **Stage 3 — `/t3-cr-loop` (Tiered Testing & Fix Routing)**:
   - At stage entry use the verified `context` projection and locked plan (legacy: `show` + `check-stage-ready --for stage3`), verify `HEAD == planCalibration.implementedSha`, patch `stage: "stage3-cr-pr"`, and reuse any registered `ownership.buildOutputs[]` cache root + repo test runner (never create per-round cold build dirs or bypass the runner).
   - Run `/t3-cr-loop` (`EXPLICIT_BASE=origin/<TARGET_BRANCH>` or local `<TARGET_BRANCH>`), capturing immutable `REVIEWED_BASE_SHA` & `LAST_REVIEWED_HEAD`:
     - **Fix routing**: `HOST` fixes localized P2/P3 directly; P0/P1 core logic or `step-back` delegates serially to `BLUE` (`isolation: "shared"`, `upsert-delegate`, Step 4 host audit).
     - **Tiered testing (hard-enforced via `t3-test-gate.py`)**: consult the task impact inventory on each change. Before expensive final verification check the intended PR base when publishing. Then follow `t3-cr-loop` `review-protocol.md` (single authoritative definition) — focused/single-platform tests on intermediate `5b` rounds, module-boundary tests on `4s`, and unlock `final-gate` (`t3-test-gate.py unlock-final --purpose stage3-final`) **once** upon convergence in `/t3-cr-loop` Step 8 for task-scoped full suites (Red + change-affected tests; never duplicate on the same SHA, and never run unfiltered whole-repo suites unless explicitly authorized). Run a required archive or Release build under the same lease. `unlock-final` ends a managed run of an older commit by itself, so do not kill it by hand. Any unexpected Step 8 failure revokes the lease and requires `t3-test-gate.py record-failure-cause`.
     - **On any rebase**: read `tdd-recovery-and-edge-cases.md` Section E1.
4. **Common Final-HEAD Delivery Gate & Authorized PR Publishing**:
   - **Exact PR-diff coverage (when publishing)**: confirm `origin/<TARGET_BRANCH>` exists (else `publish-held`), verify `PR_TARGET_TIP` is ancestor of `LAST_REVIEWED_HEAD` AND `REVIEWED_BASE_SHA == PR_MB`; if not, read `tdd-recovery-and-edge-cases.md` Section E2.
   - **Unified final-HEAD gate (ALL modes — PR or local-only; never duplicate full runs on the same SHA)**:
     1. If `workflowTier == "tdd"` and `HEAD` moved since calibration, check `compute-red-tree` (run Section D replay if changed).
     2. Reuse `/t3-cr-loop` Step 8 **Final Full Verification Gate** evidence when it already covered all required task suites (`taskMeta.testCommand`/`expectedTestIds`), cross-platform tests/builds, lint, and `verify-final-gate` on clean `VERIFIED_SHA == LAST_REVIEWED_HEAD` (fill only missing checks; any code fix MUST be committed and re-converged through `/t3-cr-loop` Step 3 first).
     3. Whenever `HEAD` changed after last calibration **OR** persisted `planCalibration.verifiedTests` does not yet record final full-scope verification on `VERIFIED_SHA`, refresh `record-calibration` on `VERIFIED_SHA` and confirm `check-stage-ready --for stage3` → `READY=1`.
     4. **Visual gate (only when the task card names it)**: Stage 2 ends, and Stage 3 publishes, only with a fresh Judge PASS or an approved waiver for the final commit. Follow `<PLUGIN_ROOT>/references/visual-gate.md`. The Judge is an independent read-only delegate, never `BLUE`, `RED` or the host.
   - Before pushing or writing `stage: "completed"`, re-verify live clean tree + `HEAD == LAST_REVIEWED_HEAD == VERIFIED_SHA` (and re-fetch `origin/<TARGET_BRANCH>` to confirm exact PR coverage when publishing), then push `git push -u origin "${VERIFIED_SHA}:refs/heads/${TASK_BRANCH}"` (with the visual gate: `t3-visual-gate.py push`) and open/update PR (read `tdd-recovery-and-edge-cases.md` Section E3 for `gh` / base-mismatch handling), and patch `crState` + `stage: "completed"`.
5. **Defer `/t3-task-cleanup`**: never auto-run after PR or local verification; preserve warm `DerivedData`, simulators, and `t3-workflow-state.json` until explicitly triggered by user or coordinator wrap-up/`settle`.
6. Report final evidence (Plan Calibration, per-ID Red→Green proof, `FINAL_SHA`, PR link or `publish-held`, and pending cleanup manifest) to the coordinator/dispatcher in **English** (`mode: "queue"` or bound sidecar receipt); only direct standalone user replies match the user's language.
