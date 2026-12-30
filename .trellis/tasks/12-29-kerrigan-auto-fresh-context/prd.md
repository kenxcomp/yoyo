# PRD: Automatic freshContext Refresh for the Kerrigan Hub on the Turn Threshold

Target branch: `main`. Baseline: `21fec6c6311f2fb44d93910486ef1b785b58cafb`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections "Goal", "Problem & User Scenario", "Locked Decisions", "Non-Goals" and "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Goal

Implement automatic `freshContext: true` context clearing for the Kerrigan hub (`kerrigan-auto-fresh-context`) modeled after `t3-branch-dispatcher`'s `dispatcher.refresh`, so Kerrigan automatically clears its provider context every `REFRESH_TURNS` (default 12) via external coordinator doorbells without requiring the user to manually type `/compact`, while preserving the same hub thread, visible chat history, zero dropped/duplicated items, and accurate `turns` reset.

## Problem & User Scenario

Today, `plugins/t3-workflow/kerrigan/inbox.py` sets `refreshDue: true` once `state["registry"]["turns"] >= REFRESH_TURNS` (12) and instructs Kerrigan to ask the user to manually type `/compact`. Worse, `turns` is only reset on `start`, so even after a manual `/compact`, subsequent turns keep nagging the user. Meanwhile, `t3-branch-dispatcher` already solves this cleanly because external callers send `t3_thread_send` with `mode: "queue", freshContext: true` — and Kerrigan's doorbells (`T3_KERRIGAN_ITEM_V1`) are likewise sent by external Coordinators via `t3_thread_send`.

## Locked Decisions

1. Automatic `freshContext: true` on Coordinator Doorbell When `turns >= REFRESH_TURNS`:
   - When `t3-kerrigan.py publish` builds the `hostCall` (`t3_thread_send`) doorbell for a hub whose `turns >= REFRESH_TURNS` (default 12), set `"freshContext": true` alongside `"mode": "queue"` (never steers or interrupts an active user turn; keeps the exact same Kerrigan thread and visible chat transcript).
   - Include clear bootstrap/reload instructions in that fresh-context doorbell message (e.g., loading the `t3-kerrigan` skill and running `turn` against the persisted hub state on disk) so the fresh provider session seamlessly resumes hub operation without losing any open items, pending replies, or requests.
   - When `turns < REFRESH_TURNS`, keep normal non-fresh doorbell behavior unchanged (`freshContext` omitted or `false`).
2. Safe `shown` / Batch Reconciliation & Delivery-Confirmed `turns` Reset (Zero Duplicates, Zero Drops, Zero Premature Resets):
   - Do NOT reset `turns` eagerly inside `publish` (if the Coordinator's `t3_thread_send` fails or never runs, the hub was not refreshed and must still refresh on the next doorbell). Only reset `turns` when the refreshed hub turn actually executes (e.g., via a tracked refresh sequence/token in the doorbell passed to `turn`, or equivalent durable delivery proof).
   - Solve the `--shown BATCH` memory gap across `freshContext: true`: after `freshContext: true` clears chat memory, the fresh session does not remember the previous turn's `batch` number from chat history. Design a clean, deterministic mechanism (e.g., explicit batch confirmation right after printing / persisted confirmation or verified `--own-read` reconciliation) so already-printed items are NOT duplicated on refresh AND genuinely unprinted/failed items are NOT silently lost.
   - Also prevent endless stale `refreshDue` nagging after a manual `/compact` (or ensure the hub refreshes automatically on the next doorbell and resets `turns` cleanly).
   - Preserve full backward compatibility with existing `~/.config/t3-workflow/kerrigan/state.json` files and existing `publish` idempotency (`repeated: true` returns the same call/requestId cleanly).
3. Minimal, Conflict-Free Scope & Doc Sync:
   - Keep ALL code changes strictly scoped to `plugins/t3-workflow/kerrigan/`, `plugins/t3-workflow/scripts/t3-kerrigan.py`, `plugins/t3-workflow/skills/t3-kerrigan/SKILL.md`, `plugins/t3-workflow/references/kerrigan.md`, and Kerrigan test files (`plugins/t3-workflow/tests/test_kerrigan*.py`).
   - Zero edits to `communication/` or `policy/` so there is zero conflict with parallel in-flight `coordinator-lead-rotate` and `heavy-build-gate-and-stale-cancel`.

## Non-Goals

- Do NOT touch Coordinator lead rotation (`communication/lead_rotate.py` / `groups.py`).
- Do NOT touch Autonomous Mode scripts (`t3-autonomous-state.sh`) or `policy/test_gate.py`.
- Do NOT weaken Kerrigan's human-quote verification, `--strict` confirmation rules, epoch fencing, or `unconfirmed` safety guarantees.

## Remaining Assumptions

- Classify any new test files in the metrics isolation guard (PR #53).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Required Completion Evidence

- CE-1: New Red-to-Green unit and integration tests proving publish emits freshContext: true on the queued doorbell when turns >= REFRESH_TURNS (default 12), omits/keeps false below threshold, and includes clear skill/state reload instructions
- CE-2: New Red-to-Green tests proving turns is NOT prematurely reset when a freshContext doorbell is never delivered, resets accurately once the refreshed hub turn executes, and avoids duplicate re-printing or silent dropping of batches across freshContext boundaries
- CE-3: New Red-to-Green tests proving idempotent publish replay, backward compatibility with existing Kerrigan state.json files, and preserved strict/quote/epoch security invariants
- CE-4: Changes strictly isolated to plugins/t3-workflow/kerrigan/, scripts/t3-kerrigan.py, skills/t3-kerrigan/SKILL.md, references/kerrigan.md, and Kerrigan tests
- CE-5: Existing regression suites (all test_kerrigan* suites, affected t3-workflow tests, metrics isolation guard, replay verify-baseline, and install-skills.sh --check) pass cleanly on FINAL_SHA
- CE-6: Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=standard) converged cleanly, and GitHub PR opened against main with verified head == VERIFIED_SHA

## Verified Codebase Facts

Paths are relative to `plugins/t3-workflow/` at the baseline. Verify each before relying on it.

- F-1. **Scripts never call the host.** The CLI reads saved host results and prints one JSON object with at most one `hostCall`, which the agent makes once. A coordinator can stop between `publish` and the send, and Kerrigan can stop between `turn` and its final reply.
- F-2. **Host contract of `t3_thread_send`.** `mode: "queue"` gives a new turn after the running one. `freshContext: true` starts a new provider session without the earlier context of the thread, like `/clear`, and never steers. The thread, its messages and its run history stay readable by `t3_thread_read`. T3 drops a repeated `clientRequestId` only within one provider session of the caller, so a repeat in a later turn can be a second message (`references/cross-repo.md`, section 10). What the host does with the same `clientRequestId` and other arguments is not known. Do not rely on it.
- F-3. **Doorbells.** `wire.doorbell` and `wire.send` (`kerrigan/wire.py`) build the call. `clientRequestId` is a hash of number, revision, epoch and hub thread. The doorbell is not stored, it is rebuilt from the state. `publish` rebuilds it on `repeated: true` (`kerrigan/inbox.py`, `Publication.store`), and `turns` can have changed in between. `accept --failed` builds a doorbell too (`kerrigan/requests.py`, `_finish`).
- F-4. **Several doorbells can queue before one hub turn.** All coordinators on the machine publish independently. Until the hub runs `turn`, each `publish` sees the same `turns`.
- F-5. **`turn`.** Every call raises `turns` by one, also the repeats while `more` is true. `--shown BATCH` equal to the stored number runs `_confirm`, which marks items `listed` and ended records `reported`. Any other or no number confirms nothing, and `items` and `closed` come again. `turn --item` changes nothing. `inbox.tell` gives `dismiss` and an ended `request` a new batch number that includes the batch before.
- F-6. **`turns` is set to 0 only by `registry._register`**, also for `reentered`. `SKILL.md` says to run `start` again after a compaction. `start` needs a fresh project listing and an own read, so a fresh session can skip it and only run `turn`.
- F-7. **State shape.** `store._check` requires the exact set of top-level keys (`TOP`) and the exact keys of each item, reply and request (`FIELDS`), `version` 1, and a seal over the whole state. An unknown key there is `Damaged`. The inner keys of `registry` and `batch` are not checked. One state file serves the whole machine. Different installed versions of the plugin (running threads, a rollback) can read and write it.
- F-8. **Other readers of the state.** `nativebridge/hub.py`, `nativebridge/contexts.py` and `nativebridge/project_groups.py` read it through `kerrigan.store` and call `inbox.survey`, `inbox._refresh`, `inbox.source_of` and `store` helpers. `nativebridge/hub.py` shows `listed` as a hint. `nativebridge/` is outside the allowed scope and must keep working unchanged.
- F-9. **What a fresh session does not know**: its thread ID, the epoch, the path of the skill, the last batch number, what it printed, and the meaning of a short user answer such as "the second one". `open` in `turn` has only the start of the summary (`wire.line`), without options. `turn --item LABEL` gives the full block. `orchestrator_capabilities` gives the thread ID. The doorbell has the epoch.
- F-10. **Proof of a showing.** `replies.Statement.check_shown` proves from the saved transcript that one earlier run showed all texts of an item. `replies.Transcript` parses the own read (limit 100, at most 20,000 characters for each item, 50 runs) and needs a running run. `retirement/messages.py` has the page parser. These proofs come from the visible thread, not from the provider context, so they work after a refresh.
- F-11. **Reference model.** `communication/group_outbox.py` (`enqueue_refresh_outbox`) keeps a `refreshSeq` per group and at most one pending refresh for each epoch and Dispatcher. The Dispatcher claims it with `--claim-refresh-seq` before anything else. Do not edit or import state from there.
- F-12. **An earlier decision is reversed.** The first Kerrigan design left out an automatic refresh, because it can run between a question and a short answer and its delivery cannot be proven (`.trellis/tasks/12-27-t3-kerrigan-hub/design.md`, section 11). The locked decisions now require it. The design must say how the hub handles a short answer after a refresh without guessing, and what counts as proof that the refreshed turn ran.
- F-13. **Tests.** `tests/kerrigan_support.py` (`KerriganFixture`) drives the real CLI. `test_kerrigan.py` `test_refresh_and_reentry_lose_nothing` pins `refreshDue` from the 12th turn. `tests/test_native_bridge*.py` use the Kerrigan fixtures. A new test file must be classified in `tests/test_observation_isolation.py`. That edit is allowed only for this classification. Support code for new tests can stay in the new `test_kerrigan*.py` file.
- F-14. **Platform.** macOS system Python 3.9 and the standard library only. Files stay near or below 500 lines. `kerrigan/inbox.py` has 457 lines and `kerrigan/requests.py` 431.

## Questions the design must settle

These are technical questions inside the locked decisions, not product questions.

1. What `publish` returns for a repeat when `turns` crossed the threshold, or was reset, after the first call. `repeated: true` must give the same call and request ID.
2. How many of the doorbells that queue before one hub turn clear the context, and what a late or second fresh doorbell does after the reset. A clearing that is not needed must not lose anything and should be avoided.
3. Whether the doorbell of `accept --failed` follows the same rule.
4. What exactly proves that the refreshed turn ran, and what happens with a wrong, old, replayed or foreign token, after a takeover, a retirement or a recovery.
5. When the count is reset inside `turn`, and what `turns` and `refreshDue` are in the result of that turn.
6. How a batch is confirmed across the refresh. Cover: printed and confirmed, printed and not confirmed, returned but not printed (interrupted run), partly printed (`more`), changed between two turns, a batch that `dismiss` or `request` renumbered, closed records (they have no single text block), and a read that is cut or does not reach far enough.
7. What happens after a manual `/compact` or `/clear`, when no doorbell comes.
8. How an old state file without the new fields is read, and what an older version does with a state that the new version wrote.
9. What the user sees. The user must no longer be asked to type `/compact`.

## Acceptance Criteria

- AC-1. With `turns >= 12`, `publish` gives one `t3_thread_send` with `mode: "queue"`, `freshContext: true`, the same hub thread, and a message whose first line is still `T3_KERRIGAN_ITEM_V1 <label> e<epoch>`. The message says how to load the skill, find the thread ID and epoch, and which command to run first. (Decision 1, CE-1)
- AC-2. With `turns < 12` the call is the same as today, byte for byte. (Decision 1, CE-1)
- AC-3. `publish` never changes `turns`. If a fresh doorbell is never sent or never runs, the next new publication asks for a refresh again. (Decision 2, CE-2)
- AC-4. The count is reset exactly once, by the hub turn that the fresh doorbell started. A wrong, old, repeated or foreign proof resets nothing and breaks no turn. (Decision 2, CE-2)
- AC-5. Items and ended records that the user has seen are not printed again after a refresh. Items and ended records that were returned and not printed come again. When it is not certain, they come again. (Decision 2, CE-2)
- AC-6. After a manual compaction the hub does not repeat a request to compact in every turn. (Decision 2, CE-2)
- AC-7. A repeated `publish` returns the same `hostCall`, byte for byte, also when `turns` changed in between. (Decision 2, CE-3)
- AC-8. A state file that an older version wrote loads and works without a migration step. A state that the new version wrote does not make an older version report damage. (Decision 2, CE-3)
- AC-9. Quote, strict, epoch and `unconfirmed` rules give the same outcomes as before, also for an answer after a refresh. (Non-Goals, CE-3)
- AC-10. Open items, pending replies and requests are complete in the first turn after a refresh, and the hub can map a short answer only after it has the full text of the candidates again. (Decision 1, CE-1 and CE-2)
- AC-11. `SKILL.md` and `references/kerrigan.md` describe the behavior. No file outside the scope of Decision 3 changes, except the classification of a new test file. (Decision 3, CE-4)
- AC-12. The suites of CE-5 pass. (CE-5)
