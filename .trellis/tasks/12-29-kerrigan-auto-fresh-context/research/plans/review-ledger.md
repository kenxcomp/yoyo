# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`
- **Effective PRD**: `570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`7b1fec476359041a655acc640c4803edf64c5480b791e4c92ea18b32678bface`, prd=`570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`8f5e3da7092bde4be0976dc8813bb49b701e841b5d153b9489de2d8dec4153ef`, prd=`570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`1871ead248f12476f6ac1f8e6b2e3647a14e0989477314348dbca5a6f635ef92`, prd=`570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`4949be1d9442d23c15a9897df88f6da41e4388ee6aeb2f971a5d9750ce27ba31`, prd=`570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`79f6800a138108094809bf5fbbb5c2b999cc0ad94c313e6a9f572f3fdabbfdea`, prd=`570061400a2d5f1d6bb6b6274c91aa43851ac66968f5b4c55916a9c1e8bf89d6`

## Classes

### D1 [BLOCKER] **[RECURRING]** — The closed-entry display text has no settled, bounded, CLI-owned form
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: [slot1#0] Section 'Recovering what the user saw' leaves the canonical closed-entry wire representation unresolved and inconsistent with three real codebase contracts. First, design.md:50 states that the printable closure block includes relevant quoted words while telling implementers to 'Reuse the existing quote fields to assemble that text when necessary to avoid serializing large quotes twice' and still budget serialized pages with _fit. Because JSON has no field-reference syntax, duplicating full quotes in a canonical text field doubles each closed entry from ~7.1 KB to ~14.2 KB and breaks tests/test_kerrigan_delivery.py:42-50 (test_many_ends_and_items_share_one_output, which asserts [(2, 0), (2, 0), (1, 1)] under OUTPUT_LIMIT = 16000), whereas omitting quotes from the CLI string and relying on the agent to splice quotes contradicts Kerrigan's verbatim-print rule (SKILL.md:21) and exact-block transcript matching (design.md:52). Second, design.md:50 requires adding the direct terminal rendering alongside existing result fields without specifying that Case.run() rather than Case._project() must attach it; tests/test_kerrigan_delivery.py:274-283 asserts exact dict equality on Case._project()'s Stop result (which intentionally omits label, added later by Case.run() at requests.py:130-135). Third, inbox._ended (inbox.py:338-344) omits replyId and design.md:50 omits replyId from the printable closure fields, so two closed replies to the same item with identical reason, detail, link, uncertainty, and quotes (e.g., two lead_changed replies after a round-trip lead takeover) render identical blocks and the first reply's display can falsely confirm and suppress the second unseen reply.

[slot2#3] The proposed proof includes closure detail and relevant quotes in full, but the existing transcript read caps each message. A valid dismissal can join several individually provable quotes into a detail longer than that cap. Paging back to earlier messages cannot recover the missing suffix of the assistant message, and the design only allows reconstruction from adjacent uncut messages. This makes common full-reply rendering unprovable for a supported input.

[slot3#0] The design requires an exact match of one canonical closed block that includes the quoted words. It also says to reuse the existing quote fields to assemble that text, to avoid serializing large quotes twice. If the CLI returns the whole text, quotes are serialized twice and pagination changes. If the hub assembles the text from fields, the block is composed by the model and the CLI has no returned text to compare with. The two instructions exclude each other. Quotes and the dismiss detail can also be long enough that the message is cut in the own read, so such an end can never be proven.
- **Disposition Note**: Step-back result: the receipt of a page replaces every comparison of entry texts. No new text for closed entries is needed. They stay as they are and are confirmed with their page.
- **Codified**: `I-4` | guard=`KRF-06 closed records of all kinds, with long quotes and details`

### D2 [SHOULD_FIX] **[RECURRING]** — Batch descriptors, issuing runs and page membership reject valid display evidence
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The receipt removes issuing-run filters but restores dependence on the latest batch number. The interrupted terminal-command row explicitly repeats a page even when its complete receipt is visible, contrary to AC-5.
- **Rounds Seen**: 1, 4, 5
- **Pattern**: [slot1#1] design.md:48 extends state['batch'] with per-entry display descriptors that record 'issuing run when available' and 'Keep prior eligible issuing evidence until acknowledgement or invalidation', while design.md:52 matches blocks 'in an eligible issuing run when known'. In the real CLI, ordinary turn (scripts/t3-kerrigan.py:39, inbox.py:418-445) has no --own-read and therefore no runId (11 of 12 turns), whereas dismiss (first call only, requests.py:413), request (requests.py:46, except Case._project() tests passing talk=None at test_kerrigan_delivery.py:275), and refreshed turn --own-read do have talk.run. Reachable failure scenario: (1) Run R10 (dismiss, terminal request, or refreshed turn --own-read) emits entry E and records eligible_runs=[R10]; (2) R10 is interrupted before printing E; (3) Run R11 executes an ordinary turn (no --own-read, runId=None), re-emits E while preserving eligible_runs=[R10], and prints E completely; (4) Run R12 wakes via freshContext or manual /compact with --own-read. Because eligible_runs is known ([R10]), reconciliation inspects only R10, ignores R11 where E was actually displayed, leaves E unconfirmed, and duplicates E to the user (violating AC-5). Moreover, inspecting all state mutators (inbox.py:266, 309, 320; requests.py:428) shows that before _refresh() runs inside turn's transaction, live unconfirmed records in state already hold the exact generation, number, rev, source link, envelope, and closure facts needed to compute the expected complete block on the fly, making batch descriptors and issuing-run tracking unnecessary persistent state that also introduces mixed-version drift when legacy turn/tell overwrites batch.

[slot2#1] The retained descriptors are useful only if the proof remains eligible. The latest batch is a page, so a higher-priority closure can push a previously printed item off it before a refresh. An unchanged item can also be printed in a run that did not issue its descriptor, through an existing full-text display path. In both cases the transcript can contain complete evidence that the proposed filters exclude, causing a duplicate full display under AC-5.

[slot3#2] The design stores a fingerprint and issuing runs for each returned entry, carries them through renumbering and reissue, and drops them on change. The stored row already determines the printed block, because label, revision, envelope and source are on disk and the source link changes only inside a turn before rendering. The issuing run is unknown for ordinary turns, which have no own read. The design also needs a second path without descriptors for legacy state, so the simpler path must exist anyway. Requiring live batch membership adds an error: a printed but unconfirmed item can fall out of the current batch when new ends fill the page.
- **Disposition Note**: dismiss and request apply the receipt rule to the own read that they already need, before inbox.tell gives a new number. A page whose receipt is visible is confirmed there, and only the new end stays open. The exclusion of the running run is deleted, because a printed receipt is the same statement in every run. No new option.
- **Codified**: `I-4` | guard=`KRF-06 dismiss and ended request after a printed page, stopped after their commit`

### D3 [SHOULD_FIX] **[RECURRING]** — The outcomes of turn with --own-read, --shown and --refresh are not defined
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — Narrowing the exception to pending tokens fixes the consumed-token scenario. KRF-04 explicitly permits a fresh run whose token stays pending, so the same failure remains reachable on the next page in that run.
- **Rounds Seen**: 1, 2, 4, 5
- **Pattern**: [slot1#2] Three related turn CLI behaviors are contradictory or left open. First, design.md:71 states that manual /compact or /clear recovers via 'ordinary turn --own-read', whereas design.md:38 limits transcript reconciliation to 'a refresh bootstrap' and specifies '--shown' for 'an ordinary turn'; it never defines whether --own-read without --refresh reconciles the batch, how --shown combined with --own-read on an ordinary turn resolves, or whether stale/missing-run --own-read raises evidence_required/exit 2 via Transcript (replies.py:24-34). Second, design.md:40, 42 and PRD AC-4 require that wrong, foreign, altered, later-run, truncated, or already-consumed refresh proofs reset nothing and break no turn, yet the existing MCP verification helper replies.check_message (replies.py:181-198) raises Stop('foreign_sender' | 'message_changed' | 'message_not_found'). The design does not state that failed delivery proofs on turn --refresh must return outcome 'turn' (incrementing turns normally, leaving pending unconsumed, and still reconciling display if a valid --own-read was supplied) rather than raising Stop refusals. Third, it does not state how a non-live/wrong/consumed --refresh token behaves when --own-read is omitted (a live token returns evidence_required, whereas a bogus token without --own-read must not break an ordinary turn per AC-4).

[slot3#4] The design says that a live claim may request evidence, that attempts are bounded, and that an ordinary turn is then allowed. It does not say who counts or how the caller moves to the ordinary turn. The CLI keeps no attempt count and must write nothing on `evidence_required`, so it cannot bound anything. The design also gives no result for a consumed token without a read, although a late fresh doorbell has cleared the context too. One implementation can loop. Another can silently run without display evidence and print seen entries again.
- **Disposition Note**: The exception for --shown is deleted. --shown and the receipt confirm the page independently of any token.
- **Codified**: `I-4` | guard=`KRF-06 two pages in the refreshed run with a used and with a pending token, KRF-03 with and without --shown`

### D4 [BLOCKER] **[RECURRING]** — The delivery proof persists more than a nonce token needs, and its re-entry rule refuses the reset for a real clear
- **Status**: `disposed` | **Disposition**: `rejected`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The simplified check treats token possession as evidence of transport behavior. The sender thread is separate from sourceThreadId in the actual transcript shape. KRF-04 promises to reject foreign evidence, but the proposed predicate does not distinguish a foreign MCP sender delivering the copied text to the correct hub.
- **Rounds Seen**: 1, 2
- **Pattern**: The pending sequence has a random nonce that only an issued doorbell carries. An agent-sent MCP message that starts the current run and carries the pending token already proves that the fresh doorbell started this run. Message fingerprints, a set of authorized senders, a sender update on each replay, bindings that outlive their item and a registration timestamp add writers and lifetimes for the same fact. Locked Decision 2 names a tracked token passed to `turn` as sufficient. The timestamp rule is also wrong in effect: a fresh doorbell that was queued before a same-thread `start` still clears the context, but its turn may not reset the count, so the next publications clear again too early.
- **Disposition Note**: Unchanged: the host transcript has no field for a cleared context (checked on a Dispatcher thread that was refreshed 11 times), Locked Decision 2 accepts a token, and the worst effect is a later refresh. Two of three step-back reviewers confirmed this, and the third asks for a stated limit, which the design has.
- **Codified**: `I-2` | guard=`KRF-04 messages that prove nothing`

### D5 [SHOULD_FIX] **[RECURRING]** — Ambiguous 'registration timestamp' risks binding startedAt instead of updatedAt and breaking legacy re-entry invalidation
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: design.md:23, 42, 44 relies on storing and rechecking 'the registration timestamp' inside the pending refresh sequence specifically to detect a legacy same-thread start ('reentered') that resets turns without knowing about the new pending refresh metadata. In plugins/t3-workflow/kerrigan/registry.py:229-236, state['registry'] contains two timestamps: 'startedAt' (set only on new-holder registration and left unchanged on 'reentered') and 'updatedAt' (updated on every _register call including legacy 'reentered', and never mutated by turn or retire). Calling this 'the registration timestamp' without naming registry['updatedAt'] risks implementing against registry['startedAt'], which would silently fail to invalidate pending reset authority after a legacy same-thread start.
- **Disposition Note**: No registration timestamp takes part in a proof.
- **Codified**: `I-2` | guard=`KRF-04 same-thread start of both versions before the doorbell runs`

### D6 [BLOCKER] **[RECURRING]** — A recent saved read can attribute the reset to a run that has already ended
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new equality guard catches a single baseline increment. Baseline re-entry can reset the counter and let later increments bring it back to the checkpoint value. The claim that the next run necessarily continues the fresh session also has no independent check in the CLI.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: The pending sequence and exact initiating message prove that a fresh doorbell reached a particular run. The reused parser takes activeRunId from the supplied file, and its freshness check only measures file modification time. If that run saves the read and stops before calling turn, a later ordinary run can reuse the still-recent file while the sequence remains pending. Every proposed state and message check can pass even though the executing run was not started by the fresh doorbell.
- **Disposition Note**: The order check uses the batch number, which every counted turn of every version raises and no start resets, so the counter case with a baseline start and 12 turns fails the proof. The acceptance of an ended read is no longer a rule but a stated limit with its exact effect. When the order is unclear, the token stays pending.
- **Codified**: `I-2` | guard=`KRF-04 ended fresh run with a counted turn, a late save, and a baseline start with 12 turns`

### D7 [BLOCKER] **[RECURRING]** — Complete text matching lacks a way to distinguish a displayed entry from text inside another entry
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The prior disposition identifies escaping as the invariant, but the new design does not specify how the existing request renderer applies it to embedded quotes. This path prints its text directly and when a choice is resumed. Escaping the structured quotes returned with closed records does not reach it.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Provenance, run identity and an exact block fingerprint do not identify the role of a matching span in assistant output. Both entries can be issued in the same run, and the complete rendering of a short item can occur inside the free-form summary of another item. The design rejects embedded quotations but defines no positive entry boundary that distinguishes a standalone display in this reachable case. A false match can mark an unseen item listed and make an informational record eligible for pruning.
- **Disposition Note**: Step-back result: the receipt of a page replaces every comparison of entry texts. Entry texts, quotes and copies are not compared, so no boundary, mark, escape or refusal is needed. Only the current batch counts, and its content is fixed before its number exists.
- **Codified**: `I-4` | guard=`KRF-06 receipt in other messages, in a longer line and of an older batch`

### D8 [SHOULD_FIX] **[RECURRING]** — An automatic clear between a hub question and its answer drops user requirements that are not stored yet
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Recovery covers only records that have a label. Some hub conversation exists only in provider context: a new requirement for which the hub first asks for the project, a question which label an answer meant, or a request for a shorter text. Before this change the user triggered the compaction. Now any coordinator can cause a clear between the hub's question and the user's reply. The rule to load candidates with `turn --item LABEL` finds no candidate for such a reply.
- **Disposition Note**: Skill rule without new state, confirmed by the step-back council.
- **Codified**: `I-6` | guard=`KRF-07 requirement whose project is named after the refresh`

### D9 [OPTIONAL] **[RECURRING]** — The print rule for an open request choice depends on chat memory since `start`
- **Status**: `optional` | **Disposition**: `optional-noted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The skill prints an open choice as full text when the user has not seen it since `start`. An automatic refresh runs no `start`, and a fresh session does not know what it printed, so the rule cannot be applied.

### D10 [SHOULD_FIX] **[RECURRING]** — Failure replay lacks a defined outcome when the original command returned no call
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: I-3 promises stable replay for accept --failed, but the call map records only fresh calls. A missing entry represents both an original normal doorbell and an original failure that emitted no doorbell. The repeat rule converts either case into a normal call when a holder is active.
- **Disposition Note**: Unchanged. Repeats without an earlier call give the normal doorbell of the current hub.
- **Codified**: `I-3` | guard=`KRF-05 failure first without an active hub, then with one, and after a new holder`

### D11 [SHOULD_FIX] **[RECURRING]** — The listing invariant excludes the existing successful reply path
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 3
- **Pattern**: I-4 permits only current-batch confirmation or marked transcript reconciliation to set listed. The successful reply path independently sets listed after verifying the prior showing. Applying I-4 to that writer would reissue answered items whose earlier display was valid under the existing rules, including displays made before the upgrade.
- **Disposition Note**: A successful reply keeps its own showing check and marks its item listed.
- **Codified**: `I-5` | guard=`test_a_sent_answer_stays_visible unchanged`

### D12 [SHOULD_FIX] — Display escaping changes the prior-showing rule for stored items
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: The proposed replacement maps two valid source strings to the same rendered string and uses that replacement in the prior-showing matcher. An older, already-listed item containing a literal marker-shaped string can have valid unescaped history and fail the new check after upgrade. Conversely, an item with two options that differ only by colon versus space after the marker prefix can pass the showing check after just one of the two rendered options appears. Both change AC-9 outcomes.
- **Disposition Note**: The escape is deleted. Item blocks, options and the showing check of an answer stay byte for byte as they are.

### D13 [OPTIONAL] — A refreshed session with an old epoch of its own thread is told to stop hub work
- **Status**: `optional` | **Disposition**: `optional-noted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 4
- **Pattern**: A fresh session knows only the epoch in its doorbell. If the same thread was registered again with a new epoch before that doorbell ran, the fence answers `superseded` with `current` naming this same thread. The skill then says to stop all hub work, although this thread is the active hub. Before this change the hub still had the new epoch in its context and could run `turn` with it.

## Implementation checks

