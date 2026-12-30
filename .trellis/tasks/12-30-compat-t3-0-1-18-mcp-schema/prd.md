# PRD: Adapt t3-workflow MCP Host Response Parsers for the T3 Code 0.1.18 Compact Schema

Target branch: `main`. Baseline: `13202b4153ec9a0b8daee5725999ba0a2e5b147d`. Workflow tier: full TDD. CR tier: high-risk. Implementation and publishing are authorized.

The sections "Goal", "Problem & Live-Verified T3 Code 0.1.18 Schema Changes", "Locked Decisions", "Non-Goals" and "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Goal

Adapt all T3 Code MCP host-response parsers in `plugins/t3-workflow/` for T3 Code 0.1.18's compact MCP response schema (`compat-t3-0-1-18-mcp-schema`) while maintaining 100% backward compatibility with T3 Code 0.1.17 explicit payloads and preserving every fail-closed security gate.

## Problem & Live-Verified T3 Code 0.1.18 Schema Changes

Live inspection of T3 Code 0.1.18 MCP responses confirmed three classes of breaking schema compaction against `origin/main` (`13202b4153ec9a0b8daee5725999ba0a2e5b147d`):
1. **`t3_project_list` row compaction**:
   - Omits `archivedAt` (when null), `deletedAt` (when null), `repositoryIdentity` (when absent), and `pinnedAt` (when absent). (`nextCursor` remains explicit `int | null`.)
   - Breaks `plugins/t3-workflow/crossrepo/host.py` (`_check_project`, `_read_pages`), which requires `"archivedAt" in row` and `"deletedAt" in row` and indexes them directly → fails with `invalid project row` across Kerrigan (`start`, `request`), cross-repo (`discover`), and all callers of `crossrepo.host.projects()`.
2. **`t3_thread_read` `items[]` default omission**:
   - `thread` object still emits full explicit fields in 0.1.18, while each item in `items[]` omits default values: `visibility` (omitted when `"local"`), `sourceThreadId` (omitted when equal to `thread.threadId`), `textTruncated` (omitted when `false`), and `senderThreadId` (omitted when `null`).
   - Breaks human-authorship and truncation checks in:
     - `plugins/t3-workflow/kerrigan/replies.py` (line 185: strict tuple check against `"local"` and `thread_id` → fails every human `reply`/`request`/`dismiss` with `confirmation_not_human`)
     - `plugins/t3-workflow/retirement/messages.py` (lines 18, 106–107: `item.get("textTruncated") is not False` flags every non-truncated message as truncated; `visibility`/`sourceThreadId` checks reject every human retirement confirmation code)
     - `plugins/t3-workflow/inquiry/answering.py` (line 70) and `plugins/t3-workflow/inquiry/asking.py` (line 123: `visibility`/`sourceThreadId` checks)
     - `plugins/t3-workflow/communication/lead_evidence.py` (line 324: `first.get("textTruncated") is False` rejects non-truncated first messages)
3. **`t3_thread_list` row compaction & schema shift**:
   - `settled` boolean is removed from listing rows and represented by `settledAt: null | "<iso>"` (absent boolean even when settled).
   - `archived` boolean is removed from listing rows and represented by `archivedAt: "<iso>"` (present when archived, omitted when not archived).
   - `latestRunId` is completely omitted from `t3_thread_list` rows (only present on `t3_thread_read`).
   - Row-level `projectId` is omitted on single-project queries (carried on the outer page envelope `page["projectId"]`; still present on each row when `allProjects: true`).
   - Idle/default fields are omitted: `waitingForInput` (omitted when `false`), `pendingBackgroundTasks` (omitted when `[]`), `pinned` (omitted when `false`), `group` (omitted when ungrouped), `parentThreadId` and `relationshipToParent` (omitted when `null`).
   - Breaks:
     - `plugins/t3-workflow/sidebar/observations.py`, `sidebar/archive.py`, `sidebar/placement.py`, and `sidebar/tidy.py` (`parse_row` maps missing fields to `None`; `row_failures` fails with `incomplete_evidence`; `tidy` relies on `row["latestRunId"]` and `row["settled"]`)
     - `plugins/t3-workflow/retirement/listings.py` (`hasGroup` checks `"group" in item`) and `retirement/facts.py` (requires non-null `settled`, `waitingForInput`, `pendingBackgroundTasks`, `pinned`, `hasGroup`, and compares `row["latestRunId"] == found["latestRunId"]` which contradicts `t3_thread_read`)
     - `plugins/t3-workflow/inquiry/gates.py` (lines 193–194, 208: rejects idle threads with `listing_incomplete` when `waitingForInput`/`pendingBackgroundTasks` are omitted)
     - `plugins/t3-workflow/communication/lead_followup.py` (line 323: `rows[old].get("pinned") is not False` misclassifies unpinned old lead as still pinned when `pinned` is omitted)
4. **Defensive audit of `t3_thread_read` `thread` parsers**:
   - Also audit and harden `thread`-object parsing in `crossrepo/host.py`, `communication/lead_evidence.py`, `autonomous/pr_evidence.py`, `retirement/evidence.py`, `sidebar/archive.py`, and `wip/evidence.py` (notably `wip/evidence.py:157` `head.get("activeRunId", "") is None` which silently returns `False` if `activeRunId` is omitted) so every host-response reader shares one consistent contract.

## Locked Decisions

1. **Single Cohesive Normalization Layer in `plugins/t3-workflow/`**:
   - Introduce a dedicated, well-structured host-response normalization module (e.g., under `plugins/t3-workflow/communication/` or `plugins/t3-workflow/host/` — keep modules concise and <= 500 lines) for `t3_project_list`, `t3_thread_list`, and `t3_thread_read` (both `thread` and `items[]`), and wire all six consumers (`crossrepo`, `kerrigan`, `communication`, `inquiry`, `retirement`, `sidebar`, plus defensive `wip`/`autonomous` checks) through it instead of scattering ad-hoc `.get()` patches.
2. **Strict Dual Compatibility (T3 Code 0.1.17 + 0.1.18)**:
   - Accept both 0.1.17 explicit fields (`archivedAt: null`, `settled: false`, `visibility: "local"`, `sourceThreadId: <threadId>`, `textTruncated: false`, `waitingForInput: false`, `pendingBackgroundTasks: []`, `latestRunId: "run:..."`, `pinned: false`, `group: null`, etc.) and 0.1.18 compact/timestamp fields (`settledAt`/`archivedAt` derivation, page-level `projectId` backfill when absent on row, omitted default fields).
3. **Non-Negotiable Fail-Closed Security Invariants**:
   - Never relax validation on explicit wrong types (e.g., `textTruncated: 0` or `"false"`, `pendingRequestCount: "0"`, `settledAt: 123`, `waitingForInput: "no"`, `pendingBackgroundTasks: {}`, `visibility: 1`, `sourceThreadId: 123`) — all must still be rejected.
   - Never weaken rejection of explicit non-default values (e.g., `textTruncated: true`, `visibility: "inherited"`, `sourceThreadId: "<other-thread>"`, non-null `archivedAt`/`deletedAt`/`settledAt`, `waitingForInput: true`, non-empty `pendingBackgroundTasks`, non-null `senderThreadId` on human messages).
   - **Contradiction Rejection**: If both legacy boolean (`settled`/`archived`) and timestamp (`settledAt`/`archivedAt`) are present on the same object and disagree (e.g., `settled: false` alongside non-null `settledAt`, or `archived: false` alongside non-null `archivedAt`), fail closed and reject the row as invalid/contradictory.
   - **`t3_thread_list` Missing `latestRunId` Safety Floor**: Never treat an omitted `latestRunId` on a `t3_thread_list` row as matching `cleanupRunId` or proving no newer run occurred. For worker archival in `sidebar/tidy.py` / `sidebar/archive.py`, verify `latestRunId` + `runCount` via `t3_thread_read` (or skip safely with an explicit reason rather than archiving blindly without `latestRunId` proof). For `retirement/facts.py`, cross-check `latestRunId` against `t3_thread_read` only when the listing row actually includes `latestRunId`, while still cross-checking `settled` and `status` and relying on `t3_thread_read` for `latestRunId` + `runCount`.
4. **Documentation & Packaging Sync**:
   - Update any affected reference docs if contracts/calls change (e.g., `sidebar.md`, `kerrigan.md`, `cross-repo.md`, `retirement` docs if needed) and verify `install-skills.sh --check` stays clean.

## Non-Goals

- Do NOT alter `pull_request_*` or `t3_environment_links` contracts unless a concrete 0.1.18 parser defect is uncovered in code.
- Do NOT weaken human-quote verification, `--strict` confirmation, epoch fencing, retirement confirmation codes, or archive-unarchive safety.
- Do NOT modify Kerrigan's `freshContext` turn-refresh behavior (owned by parallel in-flight `kerrigan-auto-fresh-context`, which also touches `plugins/t3-workflow/kerrigan/replies.py`; keep edits in `replies.py` minimal and focused on item normalization so any later rebase is trivial).

## Remaining Assumptions

- Classify any new test files in `plugins/t3-workflow/tests/test_observation_isolation.py` (metrics isolation guard).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

---

## Verified host facts (elaboration)

`research/host-schema.md` has the full field tables. They come from live 0.1.18 answers and from the public host source at the tags `v0.1.17` and `v0.1.18`. These facts decide the design:

- **F1. Two shapes from one 0.1.18 host.** Only a caller inside a thread gets the compact shape. The CLI (`t3 thread list --json`, `t3 thread show --json`) and callers outside a thread still get full rows. So 0.1.18 emits both shapes, and the version number decides nothing.
- **F2. The compact thread row always drops** `settled`, `snoozed` and `latestRunId`, always keeps `settledAt` (null or time), `snoozedUntil` and `status`, and drops `projectId` only when it equals the project of the page. The dropped-when-unset fields are `pinned`, `blockedOnThreadWait`, `pendingBackgroundTasks`, `waitingForInput`, `parentThreadId`, `relationshipToParent` and the pull request fields. `archivedAt` is present only for an archived thread, in both shapes.
- **F3. `group` is omitted for an ungrouped thread in every shape and in both versions.** The MCP host also omits it when the user has switched thread groups off.
- **F4. A settled thread can have `settledAt: null`** when the host does not know the time. A full row then has `settled: true, settledAt: null`. That is a legal host answer and no contradiction. In the compact row the same thread looks unsettled, which is the safe direction. `settled: false` with a time is never emitted.
- **F5. The `thread` object of a read is complete only on the first page.** It is reduced to `threadId`, `title` and `link` on a page read with `beforePosition` below the end, with `itemId`, or with `afterPosition >= 0` that does not reach the end. A complete `thread` object has explicit `archived`, `settled`, `settledAt`, `latestRunId`, `activeRunId`, `runCount`, `pendingRequestCount`, `worktreePath`, `projectId`, `parentThreadId` and `relationshipToParent`. It has `pinned`, `group`, `blockedOnThreadWait` and `pendingBackgroundTasks` only when they are set. It never has `archivedAt` or `waitingForInput`.
- **F6. Not in the brief:** `crossrepo/guard.py` `_check_binding` demands `projectId` and `worktreePath` from the `thread` object of every page of `--worker-read`. By F5 it refuses every Worker binding whose read has more than one page.
- **F7. A compact item also omits** `status` when `completed`, and `messageId`, `createdBy`, `creationSource` and `title` when null or empty. `nextTextOffset` is present exactly when the text is cut. `visibility` is `local`, `inherited` or `synthetic`, and every value other than `local` is sent.
- **F8. A compact project row drops** `deletedAt` always. The host lists no deleted project, so the omission is safe. `repositoryIdentity` is reduced to `canonicalKey`.
- **F9.** `nativebridge/contexts.py` imports `crossrepo.host._read_pages`, so it is a further consumer of project rows. `inquiry` and `crossrepo/guard.py` use `retirement/messages.py`, and `communication/lead_followup.py` and `retirement/listings.py` use `sidebar/observations.parse_row`.
- **F10.** Sidebar envelopes are saved files with rows that already went through `parse_row`. They are parsed again. A row in an envelope of an earlier plugin version has null for each field that was absent.

## Requirements

- **R1 One contract.** One module owns the knowledge of which fields the host omits and what an omission means. Consumers get canonical values and hold no knowledge of host versions. No consumer reads one of the affected fields from a raw answer.
- **R2 Omission is no wildcard.** An omission has its default meaning only for a field that the host is known to omit in that shape. An explicit `null` where the host sends a boolean or a list stays unproven, as today. A row that shows neither the full nor the compact shape proves nothing. The design names the discriminator and shows that a truncated or damaged full row does not become an idle row.
- **R3 Unknown stays unknown.** A compact listing row has no `latestRunId`. The canonical value says so, and no comparison with it ever counts as equal or as proof.
- **R4 Reduced `thread` objects.** A reduced `thread` object (F5) is accepted only as the identity of a later page. It never answers a question about state. A chain is judged by its first page. A later page that does carry `projectId` or `worktreePath` must agree with it.
- **R5 Cut texts.** `nextTextOffset` without `textTruncated: true` is a contradiction, and the text counts as cut.
- **R6 Project backfill.** Rows take the page's `projectId` only from their own page and only when the page names one. A row that names another project than its page is refused, as today.
- **R7 Idempotence.** Normalizing a canonical row or an envelope row again changes nothing.
- **R8 Documents.** References that describe required fields say which omissions are accepted and which evidence `tidy` needs for an archive.
- **R9 Size.** New modules stay at or below 500 lines. Files at the limit (`retirement/evidence.py` 492, `retirement/preflight.py` 500, `crossrepo/guard.py` 501, `communication/lead_followup.py` 485) do not grow past it because of this change. No new dependency.

## Behavior inventory

| Behavior | Owner | State | Coverage |
| --- | --- | --- | --- |
| Full 0.1.17 and CLI payloads give the same results as before | all consumers | retained | existing suites, unchanged fixtures |
| A project row without `archivedAt` or `deletedAt` is `invalid project row` | `crossrepo/host.py` | retired | `test_cross_repo_unit.py` `test_every_project_field_is_checked` changes its last case |
| An item without `textTruncated` counts as cut | `retirement/messages.py` | retired for an omission without `nextTextOffset` | `test_cross_repo_unit.py` cut-text cases with a deleted flag change their meaning |
| `textTruncated: null` or any other non-boolean counts as cut | `retirement/messages.py` | retained | existing "invalid flag" case |
| A row with explicit null state is incomplete | sidebar, inquiry, retirement | retained | existing cases with `None` |
| A listing row without `latestRunId` never leads directly to an archive | `sidebar/tidy.py` | retained, with an explicit reason or a verified read | new |
| A binding compares project and worktree on every page | `crossrepo/guard.py` | changed by R4 | new, with a multi-page 0.1.18 read |

## Acceptance criteria

- **AC1 Projects.** `discover`, Kerrigan `start` and `request`, `inquiry` and the native bridge accept compact project pages and give the same selection as the full pages. Non-null `archivedAt` or `deletedAt` still removes a row. Wrong types are still `invalid project row`.
- **AC2 Messages.** With compact items, a human `reply`, `request` and `dismiss`, a retirement confirmation, an inquiry answer and its collection, a lead rotation `accept` and a Worker binding succeed. Each still fails for `visibility: "inherited"`, a foreign `sourceThreadId`, a non-null `senderThreadId` on a human message, a cut text and each wrong type of these fields.
- **AC3 Sidebar.** Compact pages produce complete envelopes. `place`, `pin`, `archive-worker` and `tidy` give the same decisions as with full rows, except that `tidy` never plans an archive as proven without `latestRunId`. A busy, waiting, pinned, archived or grouped compact row is treated as such.
- **AC4 Retirement.** A clean unit with compact listings and reads reaches `clean` and completes. A row that disagrees with its read in `settled` or `status` still blocks. A different `latestRunId` blocks when the row has one.
- **AC5 Inquiry gates.** Idle compact rows pass, and compact rows with work give `background_work`.
- **AC6 Lead rotation follow-up.** An unpinned former lead in a compact listing is not `still_pinned`. A pinned one is.
- **AC7 Thread objects.** Every reader of a complete `thread` object rejects a reduced one for questions about state with its existing "missing" or "invalid" answer, without an exception that escapes. `wip` `shows_idle` answers no for a head without `activeRunId`, by an explicit rule.
- **AC8 Contradictions.** `settled: false` with a time and `archived: false` with a time are refused for rows and `thread` objects. `settled: true` with `settledAt: null` is accepted (F4).
- **AC9 Safety floor.** No path archives a Worker without a `t3_thread_read` or full row that proves `latestRunId` equal to the cleanup run.
- **AC10 Regressions.** The existing suites of `plugins/t3-workflow`, the isolation guard, `replay.py verify-baseline` and `install-skills.sh --check` pass on the final commit. Every changed existing expectation is listed in the inventory above.
- **AC11 Evidence.** Each new behavior has a stable test ID with a proven Red on the baseline and Green on the result. Fixtures are samples in the live 0.1.18 shape without private IDs, titles or paths.

## Constraints and risks

- The host answers are evidence for irreversible steps (archive, retirement, release of resources). In doubt the result is "not proven", never "idle".
- `kerrigan-auto-fresh-context` changes `kerrigan/replies.py`, `inbox.py`, `registry.py`, `requests.py`, `wire.py`, `test_kerrigan_unit.py` and `test_observation_isolation.py` in parallel. Keep the overlap small.
- Rollback is a revert of the merge. No stored record changes its format incompatibly: an envelope written before or after this change stays readable by the new code.

## Open questions

None that needs the user. The placement of the module, the discriminator of R2 and the way `tidy` gets its proof for compact rows are design decisions.
