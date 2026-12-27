# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`
- **Effective PRD**: `6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`f43052965a5093c1dc824f98db49e7be60e614889326af2b4268a5ef6063784d`, prd=`6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`651af250f7d5401c9866672cd2d82691b8d21245cd2010fe0ac89c4eb1808113`, prd=`6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`775df52640e2924af4aa094a4ad40fe0baa440b978612087272eca61457b4da5`, prd=`6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`945ebb9b1a579a39db288f78f44421a95c4776a9e917a7c6f3269ad96e377584`, prd=`6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`719ce254743439c39f698ad5c4f776583690c6b37592d5b3d5d0c106f043fef2`, prd=`6ab6048e4bb7ad1aea4bdadd3a68486744f768045769507e070325cef8eceb37`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Pre-output shownAt breaks revision visibility (I-4) on queued replies and post-turn crashes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Generation-qualified labels eliminate overlap between completed recoveries. The new generation rule does not cover an interrupted recovery followed by ordinary start in the same thread. Reissuing an identical question or branch offer can then make the old transcript satisfy display proof for the new allocation.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: `turn` writes `shownAt` on disk when the CLI runs—before the assistant finishes generating and displaying the updated revision to the user—and `reply` authorizes an answer merely by comparing `shownAt < requestedAt` while explicitly allowing `confirmation_queued` for ordinary replies. This fails in two reachable scenarios: (1) Doorbell-turn overlap: rev 1 was shown in Run 1; Coordinator updates the item to rev 2 and sends a doorbell that starts Run 2; `turn` writes `shownAt` (1-second `now_iso()` granularity vs host millisecond timestamps) at the start of Run 2; while Run 2 is still generating, the user (having only seen rev 1) types `#3 A` (queued behind Run 2); when Run 3 starts with the queued message, both the user's send time and Run 3's start time are strictly after `shownAt`, so `reply` accepts the rev-1 answer as an answer to unseen rev 2 even if live check #3 holds. (2) Crash-after-`turn`: if Run 2 fails or is interrupted after `turn` writes `shownAt` and before emitting an `assistant_message`, rev 2 is permanently marked seen on disk (collapsed to a one-liner on the next `turn`) and passes `shownAt < requestedAt` despite never being displayed in the thread. || turn writes shownAt when the CLI returns content. The user-visible assistant message comes later and may never arrive. If the user answers revision 1 while the hub has loaded revision 2 but has yet to display it, the timestamp check can bind the answer to revision 2. The same early marker can suppress redisplay of informational items after an interrupted turn. || `turn` sets `shownAt` when the CLI returns the items to the agent. The user sees them only when the agent has written its message, seconds or minutes later, or never if the run fails. `reply` then uses `shownAt` earlier than the message time as proof that the user saw the current `rev`. Ordinary queued messages are explicitly accepted, and those are exactly the messages typed during this gap.
- **Disposition Note**: The damaged file stays in place until the atomic replacement, and a missing state beside a recovery copy counts as damage. The gap came from the order of two file operations. The label rule is unchanged.
- **Codified**: `I-2` | guard=`kill start --recover after the copy, run ordinary start in the same thread, then reissue an identical item and branch offer`

### D2 [BLOCKER] **[RECURRING]** — Missing terminal lifecycle for unaccepted replies/requests and uncoupled pruning leak state, risk self-corruption, and allow reopening closed decisions
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Dismissal gives stranded claims a terminal path, and the terminal-decision check handles already-settled decisions in serial execution. The design does not hold the lock used by settlement from the decision check through the inbox write, so both accept paths can report success after the authoritative decision has closed.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: `state.json` stores `replies` and `requests` with only `acceptedAt` and `supersededBy`, never prunes unaccepted replies or requests, checks the whole document before every write (refusing to overwrite damaged state under I-6), and prunes closed/informational items to 200 entries with 'A pruned identity that is published again gets a new number'. Four defects share this root cause: (1) Permanently dead unaccepted records leak forever into every `turn` output whenever a reply/request becomes permanently un-acceptable—after `takeover` or `retire` (AC6 `stale_epoch`/`foreign_sender`), after item closure via direct chat `summary`/`resolves`, `resolution`, or `turn` closed-group sweep, after a `rev + 1` update, after `strict` `confirm_here`, after a host-refused send/launch, or when targeting an older coordinator (Section 14). (2) Referential-integrity self-corruption: if item `#5` has an unaccepted reply `R1` and direct chat closes `#5`, `#5` becomes prunable while `R1` is never pruned; once 200 milestones evict `#5`, `R1` dangles against a missing item, failing whole-document validation and bricking the hub under I-6. (3) Informational milestone churn under a shared or undifferentiated 200-entry cap evicts closed actionable decisions—allowing a stale `publish` retry to reopen an answered decision under a new `#N` (violating PRD R3.4 / I-3)—and can evict accepted replies before a crashed coordinator recovers via `already_accepted` or `mine`. (4) Unlike `reply` (keyed by `#N`), `request` defines no superseding key or slot-scoped pending-launch lock, leaving duplicate-launch prevention and retry reconciliation undefined when a `t3_thread_launch` result is unclear while the launched thread is still booting. || A reply or request leaves the unfinished set only when it is accepted or superseded by a new user statement. Several normal paths make acceptance permanently impossible without either event. `accept` refusals change nothing, unaccepted records are never pruned, and `turn` returns all of them. Items of an unreadable group stay open, and no command lets the user dismiss them.
- **Disposition Note**: accept also holds the existing shared slot lock while it checks the decision and writes. No new lock is added.
- **Codified**: `I-3` | guard=`both accept forms paused before the write against real settle-cleanup and command completion`

### D3 [BLOCKER] — New requests lack a complete human authorization and receiver claim
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Three authority/verification gaps exist between Sections 3, 8, and 9: (1) `reply` allows multiple quoted excerpts across human messages (for 2-turn clarification: 'each quoted excerpt is in a message that a human wrote in this thread, and at least one is in the running run'), yet Section 3 records only a singular `message ID` and `run of the user message`, and Section 8's `strict` check verifies only one 'recorded message'. On a 2-turn strict clarification, either both quotes fail against one message (`confirm_here`) or one message's excerpt goes unverified; additionally, checking visibility against only 'the user's message' (singular) allows quoting an older human message written before `#N`'s current `rev` was shown. (2) Section 3 requires `run of the user message, message ID, quoted words` on `requests`, and Section 9 grants an accepted `request` user-request authority even inside an enabled autonomous session (PRD R6.6) and relies on 'the same run' for repeats, yet Section 9 never specifies an own-thread message read or human-message proof for `request`. (3) Section 8 says `accept` checks 'the message that started the running run' (mirroring `inquiry/answering.py:65-73`, which requires `len(marked) == 1 and marked[0] is asked[0]`); if a user answers two items of the same coordinator in one Kerrigan turn (PRD R4.1) and the host coalesces both queued sends into one run, checking only `asked[0]` rejects the second valid reply. || The request path carries the user's supposed words and verifies the hub as sender, but it does not require the human-message proof defined for reply or bind a later branch or stream confirmation to the original requirement. The receiver also has no explicit atomic one-use admission for a launch before a group exists. Sender attribution by itself does not establish either user authority or durable consumption.
- **Disposition Note**: Section 8 defines one human proof for reply, request and dismiss, with quotes[]. Section 9 binds the requirement and later choices to one numbered request with rev, and one receiver claims it (claimedBy). An accepted request permits intake only.

### D4 [SHOULD_FIX] — Autonomous physical blockers collide across sessions via PD-xxx IDs and vanish from open items as informational-only milestones
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 10 allows `blocker` through the autonomous filter only with the ID of a pending `PD-xxx` entry of the current session, while Section 6 defines item identity solely as `(groupId, sourceId)`, forbids reopening a closed identity while stored, and classifies `blocker` exclusively as an informational `milestone` event (`state: 'info'`). In live `scripts/t3-autonomous-state.sh:1130,1355-1356`, every new autonomous `enable` resets `pendingDecisions` to `[]` and restarts numbering at `PD-001`. Consequently: (1) on a group's second autonomous session, a new physical blocker `PD-001` collides with the stored closed `(groupId, 'PD-001')` from the first session and is rejected or deduplicated against the old item, hiding a real physical blocker; (2) because `blocker` is informational-only (and `notice`/`decision` are filtered out in Section 10), an unresolved `PD-xxx` physical blocker immediately becomes `info` (not `open`), disappears from Kerrigan's open-item list after one `turn` or refresh while still blocking the coordinator, and cannot receive an answer for actionable `queue-pending` entries (such as `crossrepo/guard.py:468-487`, which queues `PD-xxx` with options under the default `external-blocker-requires-human` category). || An item is identified by `(groupId, sourceId)`, `sourceId` is the coordinator's own durable ID, and a blocker passes the filter only with the ID of a PD-xxx entry. The state script starts each session with an empty list and numbers entries from PD-001, while the group ID stays the same over many sessions. The same identity therefore names different blockers.
- **Disposition Note**: The CLI builds the identity from sessionId and PD-xxx, and the repository is part of every identity. blocker is a kind of its own that stays open until answered or resolved.

### D5 [SHOULD_FIX] **[RECURRING]** — Registration role scan misses cwd (archived/unlisted repos), host.Reads.thread rejects projectId: null scratch threads, and takeover leaves stale refresh state
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The scratch parser and turn-count reset are addressed. The scan still leaves archived rows and missing group-lock files undefined even though it requires a complete list and treats damage in the thread's own project as fatal.
- **Rounds Seen**: 1, 2
- **Pattern**: Three concrete gaps weaken `start`: (1) Section 5 steps 2-3 check only 'listed local repositories' from `t3_project_list`, but `crossrepo/host.py:51` filters out archived projects (`archivedAt is not None`, noted at `inquiry/answering.py:187`), and a user can run `start` from an unregistered local checkout. Because `cwd` itself is not loaded via `sidebar/records.load_repository('.')`, an active lead, Dispatcher, or Worker in an archived or unlisted checkout can register as Kerrigan and bypass damaged-record refusal. (2) `crossrepo/host.py:213` strictly requires `is_text(row.get('projectId'))`, yet PRD Goal requires Kerrigan to run in a repository-independent scratch thread and Section 3's registry stores no `projectId`; Section 17 #1 merely defers checking whether scratch reads carry `projectId` without defining a hub-thread read parser that accepts `projectId: None`. (3) Section 5 takeover/replacement does not reset `state.json`'s `refresh` object (`turnCount`, `pendingRefresh`), leaking the previous holder's turn count and 300-second pending-refresh lock onto the newly registered hub thread.
- **Disposition Note**: start scans the current folder, its own project and all listed local projects including archived ones. A repository without group storage is a clean result and nothing is created.
- **Codified**: `I-1` | guard=`start from another folder with an archived own project that records a live role; clean repository racing its first bootstrap`

### D6 [SHOULD_FIX] — publish has a closed-item repeat contradiction, unspecified takeover-window outcome, and unscoped doorbell clientRequestId
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Three gaps affect `publish` reliability and idempotency: (1) Section 6 'Revisions' states both 'The same digest returns the same number and the same call' (line 142) and 'A closed identity is not reopened while it is stored' (line 144). If a coordinator retries `publish` with the same `(groupId, sourceId)` and same digest after the item was already answered/resolved, line 142 would return `ready` with a doorbell `hostCall` for a closed item. (2) If a Kerrigan takeover (`K1 -> K2`, epoch `1 -> 2`) occurs between `route` (which requested `t3_thread_read(K1)`) and `publish` (which acquires `state.lock` and sees `K2`), Section 4 lists only `ready`, `closed`, `filtered`, and `direct` (no `evidence_required`) while Section 6 does not state whether a holder mismatch returns `direct` (`unproven`, writing nothing) or `evidence_required` for `K2`. (3) Section 6 never specifies how doorbell `clientRequestId` is derived; because T3 deduplicates `clientRequestId` within one caller provider session (`crossrepo/routes.py:327-331`, `references/cross-repo.md:247-263`), a doorbell `clientRequestId` omitting `rev` or `epoch` will cause T3 to silently drop an updated-revision (`rev + 1`) or post-takeover (`epoch + 1`) doorbell sent in the same session.
- **Disposition Note**: Section 6 orders the publish checks (closed first), a replaced hub gives direct/unproven without a write, and clientRequestId covers number, rev and epoch.

### D7 [BLOCKER] **[RECURRING]** — Registration and role assignment can give the hub an execution role
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The Round 2-4 candidate-and-five-hook barrier fixed the original bootstrap/bind_dispatcher/flow concurrency gaps, but introduced a self-lockout path because candidate cleanup is omitted on role refusal, damaged-record refusal, evidence_required, and abnormal exit, and the claim that five writers cover every role derived by sidebar/records.py misses freeze_cleanup_intent. || Adding ungrouped flow start covers the fifth writer in the ledger. The cleanup path independently writes cleanupIntent.workerThreadId, and the sidebar index consumes that field even when the task has no other binding. || The candidate handshake was added to close the race between the scan and the commit, but its lifetime was not defined. The fifth writer was added with a completeness claim, although cleanupIntent.workerThreadId is a further source of the Worker role.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: The role scan and bootstrap rejection run before independent commits. A bootstrap that has passed its hub check can publish after start has scanned the repository and registered the same thread. Sequential turns do not serialize a CLI invoked from another thread. An existing lead can also bind the registered hub as Dispatcher because that writer never goes through bootstrap.
- **Disposition Note**: The hand-kept hooks are replaced by one check in the two transactions that write all group and flow records. start checks read-only first, clears its candidate on every other result, and a candidate expires after 60 seconds.
- **Codified**: `I-1` | guard=`role fields taken from sidebar/records.py, each written through its real command against start; bootstrap after each unsuccessful or killed start`

### D8 [BLOCKER] — A former lead can consume an answer after group takeover
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The hub lock rechecks registry epoch and item revision while group ownership remains a prior snapshot. If lead A starts accept, lead B takes over, and A then commits the hub write, A can mark the item answered. The authoritative submit gate then refuses A, and B inherits an answered item whose effect never occurred. The same ownership gap permits publication or direct-chat closure by the former lead.
- **Disposition Note**: Ownership fence in section 3: publish and accept hold the shared repo_groups_lock from the lead check to the hub write. A pending reply to a former lead is closed with a reason and reported.

### D9 [SHOULD_FIX] — The local fallback depends on the coordinator finishing its turn
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The coordinator publishes, performs the host send, and only then writes the full local text. If the turn ends after publish and before the final reply, and the hub is retired or unavailable, a text interview question can exist only in the private inbox. A count and an optional mine call on a later interaction do not make the question discoverable in the coordinator thread. The failure table also promises local text before any write even though the sequence puts that text last.
- **Disposition Note**: route returns the unfinished items of the group with full text on every use and re-entry, also without a hub. The failure table states what is recoverable. I-8 reworded.

### D10 [SHOULD_FIX] **[RECURRING]** — Publication order can replace a newer item with stale content
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The new retention lifetime fixes the actionable decision case. The same replay mechanism remains for informational items, although PRD R3.4 applies to all items and AC5 requires stable numbers over repeats.
- **Rounds Seen**: 1, 2, 3
- **Pattern**: A different digest is treated as a new revision regardless of the producer's expected revision. An earlier publication that reaches the hub after a newer one becomes the newest visible choice. A delayed summary can likewise close an updated question by source identity alone. After pruning, the design also accepts a repeat of the same logical item as a new number.
- **Disposition Note**: Identity lines cover all item kinds and live as long as the group.
- **Codified**: `I-2` | guard=`replay of a pruned milestone and a pruned decision`

### D11 [BLOCKER] **[RECURRING]** — Relay acceptance has no durable handoff to the business action
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `unresolved` — The design resolves the earlier one-row completion error. The frozen implementation check requires a real crash through submit and takeover, and the added multi-command case is still a planned test.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: accept marks an item answered before the coordinator acts. A reply-derived commandId only deduplicates the same command envelope, and the design keeps neither a durable application state nor a frozen command in the owning coordinator. A crash can hide an unapplied answer, a reconstructed command can conflict on its digest, and interview or confirmation continuations may have no group command to look up. Direct chat can act before its summary closure with a different operation identity.
- **Disposition Note**: Under I-3, fault-inject after the first admission and after publishing the second immutable file. Check the authoritative group rows and verify an unchanged replay of the orphaned file.
- **Codified**: `I-3` | guard=`real group submit interrupted between file and record, and between two commands of one claim, then recovery by a new lead`

### D12 [SHOULD_FIX] **[RECURRING]** — Zero live coordinators does not imply a launchable slot
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The explicit launch invocation fails closed after recovery. The design does not define how a launched thread that was interrupted before bootstrap recognizes its launch on re-entry and retains the required argument. A resumed thread can fall through the universal startup command after the negative check has lost its evidence.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Discovery can correctly return none when the default slot's lead is settled, archived, or deleted, while that group's disk record is still active. The user then confirms the default branch and hits slot_occupied. The design preserves the refusal but supplies no path to finish the zero-match flow in Kerrigan. Two preparations can also target the same empty slot before either receiving thread bootstraps. || The only guard before `t3_thread_launch` is a read of the target's group records. A launched coordinator writes its group record only when it reaches bootstrap, after worktree creation, capability discovery and a fetch. The hub has the earlier launch recorded in `requests`, but the design never consults it. The receiver also marks its request accepted before bootstrap, and a thread without a group cannot `publish`. A bootstrap refusal therefore removes the request from the hub's unfinished list without any notice there.
- **Disposition Note**: The first message of the thread selects launch mode on every entry before it leads a group, and it is read again when it is no longer in the context. The revocation check stays as a cheap deterministic guard for a forgotten argument. Ordinary startup without a Kerrigan folder is unchanged.
- **Codified**: `I-9` | guard=`dismissed claim, recovered hub, receiver resumed with fresh context through the normal entry; ordinary coordinator bootstraps without a registry`

### D13 [SHOULD_FIX] — The autonomous filter uses a broader scope than grouped Autonomous Mode
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: guard.enabled_session looks at grouped state and three legacy selectors, including a repository-wide default that has no owner check. A legacy default session can therefore suppress hub questions for a group reporting ACTIVE=0. Conversely, damage in an unrelated legacy file can make the helper throw even after finding the real enabled group session, causing the design to pass otherwise filtered traffic.
- **Disposition Note**: publish reads only the grouped session file through an extracted reader. A damaged own file gives direct/session_damaged. enabled_session is unchanged for its callers.

### D14 [SHOULD_FIX] — Refresh recovery omits clarifications that have no delivery record yet
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The disk schema stores prepared replies and requests but omits unanswered routing choices and branch confirmations. The rule to refresh only when no clarification is open does not cover a queued refresh that runs after a later turn opens a clarification, or a user who clears context manually. In either case, a short follow-up such as a branch confirmation can lose the requirement it refers to.
- **Disposition Note**: Open choices are stored with the request, so a short answer after a refresh finds its requirement. The automatic refresh is cut, the user triggers it.

### D15 [OPTIONAL] — Strict relay path and standalone mine subcommand add complexity above the 600-900 line target
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The design estimates ~1,080 production lines (above the PRD's 600-900 line target) in part because it includes both a `strict` relay verification path (requiring the coordinator to fetch full `view: 'messages'` pages of the long-lived multi-repo Kerrigan thread on `accept` and fall back to `confirm_here`) and a separate `mine` CLI subcommand alongside `route` (which already reads `state.json` and counts the group's open items). Section 2 itself acknowledges that cutting `mine` (folding it into `route`) and always confirming `strict` actions in the coordinator thread weakens no locked decision, while removing the `strict` relay path also avoids pulling large multi-repo hub transcripts into a coordinator and eliminates the multi-turn strict provenance edge case.
- **Disposition Note**: mine is merged into route, and the second host read for strict answers is cut.

### D16 [OPTIONAL] — Rollback order can leave an orphaned installed skill
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The rollback wording permits reverting before uninstalling. The baseline installer enumerates only its own skill list, so it cannot remove the Kerrigan symlink after the new skill has disappeared from that list.
- **Disposition Note**: Section 14 fixes the rollback order: uninstall with the newer installer before the revert.

### D17 [OPTIONAL] — Refusing all control characters contradicts the claim that every valid notification fits
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: Line breaks and tabs are control characters. The design refuses control characters in every envelope field and also says that the limits hold every valid group notification. Decision cards and confirmation cards are multi-line text.
- **Disposition Note**: Line breaks and tabs are allowed in summary, options and rationale.

### D18 [OPTIONAL] — No documented recovery from a damaged hub state file
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: All hub state is in one file. A damaged or unknown-version file makes every hub command fail and is never overwritten, which is correct, but the design names no step with which the user can start the hub again.
- **Disposition Note**: The error names the file and the recovery step. Documented in section 3.

### D19 [SHOULD_FIX] — The live launch check needs to prove that the actual receiver accepts the first message
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 4
- **Pattern**: The design requires the first launch message to pass the full receiver predicate. Its live checklist only confirms sender attribution. Existing launch verification demonstrates a narrower check. A release check that stops at sender attribution can pass without showing that the zero-match route actually reaches bootstrap.
- **Disposition Note**: Gate AC9 on a live receive-and-bootstrap result. A saved fixture can cover malformed and repeated messages, while the host check establishes actual first-message provenance.

## Implementation checks

- [ ] D1 [BLOCKER] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-kerrigan.py reply and request --continue (plus live T3 host queued-message probe)","expected":"Case (1) and (4) return not_shown; (2) succeeds; (3) accepts rev 1 for ordinary items, returns confirm_here for strict items, and returns item_changed for rev 2; the live host message triggers human_failure == 'confirmation_queued'.","invariant":"I-2 and I-4: an answer or choice is accepted only when an earlier assistant run in the same thread displayed the complete current label, summary, and options/choices after the current allocation, and a queued message is accepted only for rev 1 when its quote names #N.","scenario":"Run (1) crash after turn before assistant output, (2) split assistant messages with multi-line summary/options, (3) queued reply '#5 A' against rev 1 vs rev 2, and (4) start --recover followed by an identical question/branch offer in the same thread; separately send a message while a live T3 hub turn is running."}
- [ ] D11 [BLOCKER] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-kerrigan.py accept/route combined with python3 -B plugins/t3-workflow/scripts/t3-flow.py group submit and group bootstrap --takeover","expected":"route reports the orphaned immutable command file path to the new lead; resubmitting that exact file passes publish_immutable_json digest verification and admits the command once; once admitted in any status (including completed or rejected), route reports admitted and accept --done closes the item.","invariant":"I-3: an accepted reply is applied at most once and survives a crash between publish_immutable_json and group record commit as well as lead takeover, without digest conflict or duplicate admission.","scenario":"Accept a reply, interrupt group submit immediately after publish_immutable_json creates commands/<groupId>-<cmdId>.json and before group_transaction writes commands[cmdId], perform group bootstrap --takeover to a new lead, call route, resubmit the returned frozen command file, and run accept --done; repeat with an already-completed and an already-rejected command row."}
- [ ] D11 [BLOCKER] {"entrypoint":"t3-kerrigan.py accept --reply, route and accept --done, together with t3-flow.py group submit and group bootstrap --takeover.","expected":"Route reports the first admission without completing the claim. The second action is admitted once, using the exact frozen file when it exists. Completion follows only after both rows exist.","invariant":"A claim survives lead takeover. Each required action is admitted once, and the claim remains open until every required action has an admission row.","scenario":"Accept an answer requiring two commands. In one run, interrupt after admitting the first command. In another, interrupt after publishing the second immutable envelope and before its group row is written. Take over the group with a new lead in both cases."}
- [ ] D12 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-kerrigan.py dismiss and python3 -B plugins/t3-workflow/scripts/t3-flow.py group bootstrap","expected":"In (a), dismiss closes the request as dismissed, T1's subsequent bootstrap from the worktree is refused, and T2 bootstraps the slot cleanly; in (b), dismiss waits on groups.lock, observes T1 leading the slot, clears revocation, and closes the request as applied.","invariant":"I-9: one repository slot has at most one unfinished launch, and a dismissed claimed launch can never later bootstrap the slot (even after waking from settled), whereas a claimant that already won bootstrap before dismiss closes as applied.","scenario":"Launch coordinator T1 for (repo R, main), have T1 claim the request, then run (a) dismiss before T1 invokes bootstrap from a linked worktree of R followed by a replacement launch T2, and (b) T1 paused inside groups.lock during bootstrap while dismiss runs."}
- [ ] D19 [SHOULD_FIX] {"entrypoint":"Kerrigan request, live t3_thread_launch and t3_thread_read, then accept --request and t3-flow.py group bootstrap.","expected":"The actual message passes all receiver checks, one claim is recorded, the thread bootstraps the confirmed slot, and repeated acceptance creates no second claim.","invariant":"A launch receiver claims a request once only when its complete first message carries the exact stored request from the registered hub.","scenario":"From a scratch hub, confirm the default branch of a local repository with no active coordinator and use the unmodified first-message evidence from the launched thread."}
