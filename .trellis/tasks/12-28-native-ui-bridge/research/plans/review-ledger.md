# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`
- **Effective PRD**: `d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`c84853d1fbc8c176f2c7103e672820b84cc3d7a14126dc520fca832ed611ef1a`, prd=`d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`30d2b5cfefbdcb2ee74e7a0db55c6e7f5ca8786797addbcff7426bb2662d83bf`, prd=`d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`54411de80b75205e83a68f71f24c997b9c519cb0b600ba3a9c647032636c15ab`, prd=`d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`c465da7beee2ec7791f7711a16a43505f59da8c128241dec72bfb672d8f76214`, prd=`d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`8a6865cd6d9be56ce0c1be1e7d34bb25394777ef18c9212eccab6303e247db76`, prd=`d5d1bf0575a9e409b063978807f8f43e6b7a3d8af44e5a9bf99427af9888c10b`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Bridge has no contract to verify, renew or revoke the helper-backed renderer lease
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The adopted control operations revoke future HTTP admission. They leave a separate admitted request able to reach its first owner effect after the renderer closes or is replaced. The current snapshot explicitly distinguishes a lock wait from a started write.
- **Rounds Seen**: 1, 4
- **Pattern**: The design requires Layer 1 capability detection and presence renewal to enforce a verified helper lease, configured frontend source, custom frontend identity, and immediate lease termination when a renderer closes or is replaced (I-3, F1, R6.2). However, the only control-socket interaction specified for the companion helper is checking bridge instance liveness (line 32), while pairing state lives exclusively in helper memory (line 30) and Layer 1 adds no cryptographic verification dependency (line 30). Because discovery.json contains a single shared per-start bearer, Layer 1 has no way to verify that a POST /v1/consumer request carries a helper-issued consumerId, matches the configured frontend source, has helper-confirmed renderer liveness on renewal, or was revoked when the renderer closed. | The helper verifies the renderer key, but the design leaves the Layer 1 side of that trust relationship unspecified. The renderer-facing hello is described as bearer-authenticated and bound to a consumer ID, while the bridge has no defined authoritative source for that binding or its revocation. The HTTP admission rules also omit what happens to subsequent requests and outstanding confirmations when the paired renderer closes while the bridge stays up. A bearer proves local access under the existing account boundary and cannot establish renderer-session liveness on its own. | Embedded mode requires a consumer bound to a verified helper lease, and presence renewal requires helper-confirmed liveness. The helper creates the consumer ID and keeps the pairing in its own memory. The design gives the helper only two interactions with Layer 1: reading discovery and checking instance liveness over the control socket. No operation tells the service which consumer ID is paired, which configured source it belongs to, when the lease ends or when the renderer is replaced. After a restart the service has no memory of any consumer, so it cannot distinguish an issued consumer ID from one invented by any bearer holder.
- **Disposition Note**: Common cause with D14: a permission was checked at one step and used at a later one. One start check under the owner locks now orders lease revocation, expiry and drain against the first owner effect. It also carries the expected-state comparison, so no second mechanism exists.
- **Codified**: `I-3` | guard=`Hold each owner lock, admit a confirmed write, revoke the lease over the control socket, release the lock: lease_revoked and no owner effect. Revoke after the start check: the owner write completes or rolls back.`

### D2 [BLOCKER] **[RECURRING]** — Bridge-issued operation IDs have no issuance endpoint or mechanism for single-step direct writes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design requires every direct write to carry a short-lived bridge-issued operation ID bound to its canonical payload and stipulates that invalid or expired IDs cannot become new requests after eviction or restart (line 47). Yet the HTTP contract (line 40) only exposes GET /v1/operations/{id} and module action endpoints, and single-step direct writes (audit confirm, rule.create/move/revoke, snapshot.create/rename/delete, combo.save/delete, session.plan, models save, preset.save/delete, uiDesign.save) have no prepare step. Clients therefore have no defined way to obtain a valid bridge-issued operation ID before calling POST /v1/*/action. | The replay contract depends on a short-lived operation ID that the bridge issues and binds to the canonical payload. The route list has only GET /v1/operations/{id} for lookup. Preparation exists only for strict replies, settlement and adoption. The ordinary direct actions therefore have no specified way to obtain an ID. If clients invent IDs instead, the stated rule that expired or evicted IDs can never become new requests cannot be enforced.
- **Disposition Note**: Client-generated UUID plus instance ID, reserved by an exclusive file. Unknown IDs of another instance are refused, so pruning is safe. No issuing route is needed. Section 'HTTP contract and mutations'.
- **Codified**: `I-6` | guard=`Send the same operation ID twice, with another payload and after a restart: the recorded outcome, operation_conflict and operation_expired, and never a second owner effect.`

### D3 [BLOCKER] **[RECURRING]** — In-memory CLI-only context registration loses repositories on bridge restart and fails in Kerrigan-free workspaces
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design requires reconnecting renderers to issue new context handles and refresh T3 facts after a bridge restart without user action (line 34, F1, R2.4), while restricting POST /v1/contexts to attaching T3 catalogs and runs only to already-registered contexts (line 45) and accepting new repository/thread registration solely via CLI register-context (lines 18, 45) with no persisted repository catalog (line 22). In the real codebase, Project Group records live inside each repository's Git common directory (communication/group_store.py:150), model-settings.json keys projects only by SHA-256 digest (model-settings/settings.py:217-220), and Kerrigan is optional and absent before first use (kerrigan/store.py:82-87, docs/agent-architecture.md:72). Consequently, any workspace that has never enabled Kerrigan—and any workspace after a bridge restart—has zero discoverable repositories for Groups, Audit, Retry, and Models unless an external agent manually re-runs register-context. | Projects and threads without Yoyo records become addressable only when a local agent runs register-context. The browser may attach facts only to contexts that are already registered. The design does not say whether registrations are persisted. It tells the renderer to obtain new context handles after reconnect, but if registrations live in service memory there is nothing left to issue handles for. Idle expiry makes this an ordinary event, and the design does not define the idle period or whether a 15-second heartbeat counts as activity.
- **Disposition Note**: Private contexts.json that is revalidated on use, registration through CLI, skills or helper, 30 minute idle rule with lease activity. I-8, AC3.
- **Codified**: `I-8` | guard=`Register a repository without Kerrigan or Yoyo records, restart the service and read it again without a new command.`

### D4 [BLOCKER] **[RECURRING]** — Carry the confirmed cleanup scope through Worker execution
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The frozen manifest and live entry comparison catch a retention change that occurs before the reread. They leave a committed retention change after the reread unenforced. The workflow writer already takes a shared state lock, while the design gives the removal no matching lock boundary. A same-second update to global cleanup eligibility can also leave both updatedAt and the target entry unchanged.
- **Rounds Seen**: 1, 2, 3
- **Pattern**: The lead compares the preview digest before submitting a queued task.settle, but the design then relies on the ordinary Dispatcher binding. That binding freezes the Worker and its checkout, while the cleanup skill reads the current child-resource manifest. A newly recorded eligible child resource can therefore enter the deletion scope after the lead's comparison without changing the Worker or host worktree binding. The ordinary cleanup skill can also touch temporary files, simulators, and build outputs outside the preview's listed worktrees and branches. | The preview digest D1 is compared only by the lead before it submits task.settle. The Dispatcher and the Worker act later in separate runs. The Dispatcher checks worker and worktree identity, not the previewed resource set. The Worker then evaluates its current manifest and deletes from that. If the manifest, a child worktree or the task HEAD changes after the lead's comparison, resources outside the confirmed preview can be removed. The repository already has a mechanism for this, but the design does not use it.
- **Disposition Note**: Simplified. The manifest file, the reread before each removal and the updatedAt rule are removed. I-10 now promises only what the existing digest comparison proves: nothing is deleted unless the inputs equal the confirmed preview. Later removals follow the existing cleanup skill unchanged. The window between check and removal exists today for coordinator retirement, is stated as a known limitation, and is not widened by the bridge. A lock across the cleanup procedure is a separate change to that skill.
- **Codified**: `I-10` | guard=`Real cleanup path: after the lead submitted the settle command, add a child resource, move a child HEAD or mark a child as retain; check-inputs reports a change and nothing is deleted.`

### D5 [BLOCKER] **[RECURRING]** — Preserve the retry retention choice across interrupted adoption
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The first adoption call derives cleanup from keepOthers, but the design delegates explicit recovery to an owner that does not save that choice in pendingResolution. An interruption after checkout application and before the final session write leaves a recoverable adoption whose original retention choice cannot be recovered from the owner record or from the proposed request digest. A later finalize can preserve the adopted checkout and still remove candidate worktrees through the owner's default cleanup behavior.
- **Disposition Note**: The bridge always adopts with cleanup=False and removes candidates in a separate step. keepOthers is recorded in the journal, and recovery keeps everything when it is missing. No record schema change. AC8.
- **Codified**: `I-6` | guard=`Interrupt an adoption with keepOthers between the checkout change and the final record, restart and finalize: every candidate worktree remains and no patch is applied twice.`

### D6 [SHOULD_FIX] **[RECURRING]** — Make interrupted retry ref and worktree changes attributable
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Saving result metadata before removal closes the reported crash window after the first removal. It leaves a stale capture eligible for force removal and leaves a new pre-save failure in the proposed retry path. If a worktree survives the first cleanup and changes, the next pass overwrites the already recorded post-cleanup ref before publishing its new SHA. | The revision fixes the order (pin all, save the record, then remove), so a crash before the final write no longer loses the reference. It does not protect the saved reference from the repeat that it prescribes: 'A repeat after a crash finds the saved fields, pins a worktree that still exists again'. If the interruption falls inside one removal, the repeat replaces the only named reference to the late changes with a partial tree and reports the candidate as cleaned. If the .git file of the worktree was deleted first, capture fails instead, so the candidate stays retained on every repeat and the promise that a repeat finishes does not hold.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Moving a revision check before the first effect closes the stale-state race, but it does not associate the owner's generated resource identities with the journal before Git changes begin. A crash after creating a snapshot ref or a candidate worktree and before writing the retry record leaves changes the bridge cannot safely attribute to that operation. Deleting a snapshot has the reverse ordering and can leave a ref after its record is gone. Reporting uncertainty prevents a duplicate dispatch but supplies no recovery path for these partially completed effects.
- **Disposition Note**: Step-back assessment: recovery rules belong to the retry owner alone. The cleanup now handles one candidate after the other (capture, pin, save record, remove), so the capture still directly precedes the removal as today. A saved post-cleanup ref is never moved. The all-candidate pass of the previous revision is removed.
- **Codified**: `I-6` | guard=`Change a candidate after adoption; stop after the first removal, and in a second run inside a removal, once with the .git file gone. The saved post-cleanup ref keeps the changed content, a complete repeat finishes, and a changed or unreadable directory is retained.`

### D7 [SHOULD_FIX] **[RECURRING]** — Give Kerrigan request continuations a complete bridge contract
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design declares continue.instruction and gives a numbered-offer example, but the snapshot omits a distinct choosing request and its prompt and offers. It also leaves the exact branch-naming instruction unspecified. Existing requests can remain in choosing with a branch prompt and no numbered offers, so the embedded renderer has no defined way to discover the pending choice and issue the required continuation.
- **Disposition Note**: Unfinished requests are projected through request_facts, with three closed continuation messages and a chat link for the rest. Second revision: the reply of the discarded round run-p3-r02-1798429042-9763 (discarded because the parent edited design.md before finishing the round) reopened this class. Typed fields come from the request row. An unshown choice goes through targeted display and a second submission.
- **Codified**: `I-5` | guard=`Feed the numbered, branch and interrupted continuation of a request through the real Kerrigan commands, also for a prompt that only the embedded view has shown.`

### D8 [SHOULD_FIX] **[RECURRING]** — Prove human reply provenance in the installed T3 composer
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The design settles that existing owner gates decide whether a native composer submission counts as a human reply. The planned transcript fixtures exercise those gates but do not establish that the installed custom frontend's actual composer path writes the required provenance and freshness fields. The design records that this desktop proof is still outstanding.
- **Disposition Note**: Make the real composer check an I-5 acceptance gate and retain its transcript-derived result. Keep the existing fixture tests for owner behavior.

### D9 [SHOULD_FIX] — The control socket location can exceed the AF_UNIX path limit on macOS
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design puts a private control socket under an account-private directory keyed by a T3-home digest and requires directory-relative access. An AF_UNIX address is a path with a small fixed limit, and Python offers no bind relative to a directory descriptor. With the repository's usual full SHA-256 directory name, the path under a normal home already fails to bind. With a shortened digest it still fails under a typical macOS temporary home, which the required isolated tests use. Status, stop, upgrade, register-context, helper liveness and capability all depend on this socket.
- **Disposition Note**: Short directory name, a 100 byte limit and a deterministic owner-checked fallback under /tmp. The path is recorded in discovery. AC3.

### D10 [SHOULD_FIX] **[RECURRING]** — Bounded pre-write lock waits are not covered for owners that block indefinitely
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The design settles that pre-write lock waits are bounded. The retry, settings and strategy owners use a blocking exclusive flock with no timeout, unlike the Kerrigan and group stores. A bridge thread that waits there cannot be cancelled. It holds an admission slot and can stall drain while a standalone process keeps the lock. The acceptance table does not exercise this case.
- **Disposition Note**: Add a parameterized lock-contention test for every direct-write owner that the bridge calls, and an implement.md check that no bridge path reaches an unbounded flock.

### D11 [SHOULD_FIX] **[RECURRING]** — Shutdown and deadlines can interrupt owner Git writes that roll back only in process
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design promises to bound pre-write lock waits, track and reap service-owned Git subprocesses on shutdown/write deadlines, and recheck destination checkout state before Git writes under both the retry store and checkout adoption locks. In the real codebase: (1) all four non-group/non-kerrigan write locks—Settings.locked() (model-settings/settings.py:358-363), save_preferences() (policy/preferences.py:109-113), RetryStore.locked() (retry/store.py:170-175), and _checkout_adopt_lock() (retry/snapshots.py:279-285)—use unbounded blocking fcntl.flock(..., LOCK_EX) with no timeout, so a concurrent standalone writer can stall bridge workers and shutdown drain indefinitely; (2) _run_temp_index_apply() (retry/snapshots.py:601,609,620) intentionally passes timeout=None to git apply --index so adopt_worktree() can execute byte-exact rollback on failure (retry/snapshots.py:855-896), whereas killing git apply or git update-ref on a write deadline bypasses rollback and can leave stale .git/*.lock files; (3) _checkout_adopt_lock() opens a new file descriptor and takes an exclusive flock, which is non-reentrant within the same process, so acquiring it around resolve_session/adopt_worktree would self-deadlock, while resolve_session Phase 1 (retry/store.py:768-776) currently pins candidate Git refs before adopt_worktree acquires _checkout_adopt_lock. | The drain rule allows an admitted write to be interrupted at a deadline and recorded as uncertain, and it lets shutdown reap Git subprocesses. Retry adoption deliberately runs its checkout-writing git apply without a timeout. Its byte-exact rollback is Python code that runs after the subprocess returns. Planning also removes created worktrees and refs in an exception handler. If the bridge kills Git and exits when the drain budget ends, a routine stop, upgrade or idle exit can leave a partly patched checkout or orphaned worktrees that the owner would otherwise have completed or rolled back.
- **Disposition Note**: An owner write that has begun is never interrupted. Stop reports draining. Guarded adoption checks once under the store lock and once inside the owner's own checkout lock. I-9, AC3, AC8. Second revision: the reply of the discarded round run-p3-r02-1798429042-9763 (discarded because the parent edited design.md before finishing the round) reopened this class. The owner takes store lock and checkout lock before the first effect of a bridge adoption or recovery. Contention is busy and never uncertain.
- **Codified**: `I-9` | guard=`Stop, signal and replace the service during a real git apply: the owner write completes or rolls back, and the checkout is never left half-written.`

### D12 [SHOULD_FIX] **[RECURRING]** — Kerrigan composer instructions fail real quote-label checks on strict/queued free answers and conflate opaque handles with T3 projectId
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Two mismatches exist between the designed Kerrigan composer instructions and the live Kerrigan parser/validators. First, for Free answer (line 61), the design says the hub quotes only the verified answer sentence after 'My answer:'. In plugins/t3-workflow/kerrigan/replies.py:78-81, Statement.names() searches only the quoted substrings in self.rows, not the surrounding user message; both strict replies (replies.py:160-162) and queued rev=1 replies (replies.py:90) require said.names(label, rev) to match inside the quoted text, so stripping the '#N rR' prefix causes Stop('confirm_here') on any strict free answer (also omitted from the table) and Stop('item_changed') on any queued rev=1 free answer. Second, for New request (line 65), the instruction emits 'project P1' for 'request --project P1', where crossrepo/host.py:157 requires a T3 host projectId rather than a bridge-issued opaque handle (line 44), and kerrigan/requests.py:52 requires one of --project/--path/--name while multiple T3 worktree projects can share one Git common directory (crossrepo/host.py:173-176); the table also omits the PRD R5.1 case where the user submits a new request before selecting a project.
- **Disposition Note**: The hub quotes the whole message with the label. Strict free answer added. P1 is the T3 project ID. A request without a project is defined. AC6.
- **Codified**: `I-5` | guard=`Feed the strict free answer, a queued first revision and requests with and without a T3 project ID through the real reply and request commands with saved transcripts.`

### D13 [SHOULD_FIX] **[RECURRING]** — Capability detection leaves the verified-different-frontend fallback reason undefined and unreachable
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design requires capability detection to emit a closed fallback reason for 'verified different frontend' (matching PRD AC9 'another custom frontend'), yet immediately states that 'A path basename or an unconfirmed marker supplies no positive consumer identity' without defining any evidence rule that classifies a configured customFrontend (directory or dev server) as a different frontend rather than 'unconnected consumer'. Without a concrete classification criterion, the 'verified different frontend' branch cannot be deterministically implemented or tested.
- **Disposition Note**: Ordered decision table with one reason for each observation. The Layer 2 manifest is only a negative criterion. AC9.
- **Codified**: `I-3` | guard=`Run one detection case for each reason of the ordered table, including a readable frontend directory with another appId and a development server; only a live lease gives embedded.`

### D14 [SHOULD_FIX] **[RECURRING]** — Model Settings and Autonomous Audit writes omit the Dispatcher write fence and grouped-session scope resolution
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The ledger treats a later binding as equivalent to a write that occurred before it. Group creation has a reachable intermediate state that invalidates that equivalence. It can finish copying model settings, block on the existing strategy lock, and leave no group file for either bridge check to see. A bridge model save can succeed during that interval and never reach the new group scope.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: Repository architecture and skills strictly prohibit background Dispatcher threads (activeDispatcherThreadId and retiredDispatchers) from mutating model settings or autonomous state, and prohibit saving grouped-session preferences under a rotating lead thread ID instead of the immutable groupScopeId ('group-<groupId>'). The design says to use the thread storage key for group scope on grouped tasks, but never defines refusing POST /v1/models/action or POST /v1/audit/action when the target context resolves to a Dispatcher thread, nor enforcing leadThreadId-to-groupScopeId mapping when a grouped lead thread context is passed. Writing to a raw leadThreadId silently orphans overrides that grouped dispatches never read.
- **Disposition Note**: The previous claim that a later binding is equivalent to an earlier write was wrong for group creation, which copies preferences before it publishes the group. The repeated check inside the owner lock is replaced: scope-dependent writes hold the existing repo_groups_lock from scope resolution to commit, as group creation, Dispatcher binding and group closing do.
- **Codified**: `I-5` | guard=`Pause real group creation after its copy of the model settings and attempt a save for the founding thread; no successful save stays behind in the thread layer. Bind a Dispatcher while a write waits; it is refused with unchanged records.`

### D15 [SHOULD_FIX] **[RECURRING]** — Scoped autonomous session discovery and catalog-absent model reads conflict with existing store layouts and resolvers
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The revision fixes GET /v1/models when the catalog is absent. It still directs the adjacent preset.delete route to the same failing projection after an irreversible owner effect. The request can delete the preset and fail to return the completed result.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: Two read-path assumptions in the design contradict the real storage and resolver code. First, line 75 says GET /v1/audit returns selectable active, scoped, and archived sessions by extracting bounded session enumeration from autonomous_audit/sessions.py. However, scoped sessions (--scope <label>) are stored under a completely separate sibling directory <base>/<slug>-<sha256('scope:' + label)[:12]> with GIT_COMMON_DIR='' (scripts/t3-autonomous-state.sh:198-204, autonomous_audit/sessions.py:61-67), so enumerating ctx.base / ctx.project_key can never discover scoped sessions. Second, line 45 requires local history/reads to stay accessible when the live T3 catalog is absent or expired while line 85 reuses display resolution with followed profiles; in model-settings/settings.py:297-308 and model-settings/profiles.py:169-170,432, Settings.state() and profiles.resolve(..., display=True) fail with AttributeError or SettingsError whenever settings.models is None and any active scope has a profile.
- **Disposition Note**: Settings.change gets an optional argument that returns only the new revision. The bridge answers all model actions with the same catalog-free projection as the read. The panel keeps its response.
- **Codified**: `I-4` | guard=`Delete a preset with an expired catalog and a followed profile: completed result with the new revision and no second effect on a repeat. Select each of two live sessions, rotate one, and refuse a handle from another scope.`

### D16 [OPTIONAL] — Bridge retry sessions would record a problem type and cause that the user never chose
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: Problem and cause grouping stays in the standalone panel, so the embedded UI does not collect these values. The design does not say what session.plan passes for them or whether adoption records metrics. The existing panel defaults would label every bridge session as implementation and other, and a resolved session can publish those labels as a comparison event.
- **Disposition Note**: The bridge passes empty problem and reason values.

### D17 [OPTIONAL] — The design does not answer the PRD question about size and first-version omissions
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The PRD asks what can be left out of the first version and sets a target of about 15 production files and 1,500 to 2,200 production lines, with a reason for more. The design adds a control channel, an operation journal, context admission and guarded owner entry points, but gives no estimate, no list of deferred parts and no reason for exceeding the target.
- **Disposition Note**: Budget of 15 files and 3,000 lines with the reason, and a list of what is left out.

### D18 [SHOULD_FIX] **[RECURRING]** — The adoption recovery table does not match the owner's pending sub-states and terminal outcomes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The prior disposition correctly separates unwritten, uncertain and terminal states. The new resume path exposes a mismatch when the candidate is edited after an unwritten interruption. The owner can preserve the edit in a post-cleanup ref and still apply the older pinned result. After the owner commits, a crash before the bridge records the response can also leave the terminal row without its proposed attribution value.
- **Rounds Seen**: 4, 5
- **Pattern**: The table classifies an adoption only by whether a pending or a resolved record is present. The owner distinguishes more. A pending record with writeStarted=false is unwritten, and the owner refuses finalize for it. A resolved session can also have been cancelled, rejected or resolved with another winner. One row therefore offers no usable way to finish the adoption, and another reports success for a session that was not adopted.
- **Disposition Note**: Resume, finalize and abandon now preview and confirm the resultSha that the pending record has pinned, and say that later candidate edits are not part of the adoption. A finished adoption is matched by the backup ID, which the bridge records before the call and the owner saves as preAdoptRef. adoptedAt is no longer compared. No new record field and no new recovery path. The remaining evidence is executable: the two owner cases in AC8.
- **Codified**: `I-6` | guard=`Edit a candidate after an unwritten interruption and resume: preview and applied patch are the same pinned result. End the process after the final session record and before the journal entry is completed: the lookup attributes the adoption to its operation only.`

## Implementation checks

- [ ] D10 [SHOULD_FIX] {"entrypoint":"POST /v1/retry/action, POST /v1/models/action and the CLI stop command against the running service with real stores","expected":"The request returns busy within the limit, the owner records and Git refs are unchanged, other modules still answer, and stop ends the service within the drain budget with no remaining process.","invariant":"A direct bridge write waits for an owner lock only up to its configured limit, then returns busy with no effect, and a waiting request never blocks service shutdown.","scenario":"A separate process holds the retry store lock, the checkout adoption lock, the model-settings lock or the strategy lock in turn while a bridge write is sent, and stop is then requested."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"Submit through the actual T3 0.1.17 or newer custom frontend composer, read the saved transcript through t3_thread_read, and invoke t3-kerrigan.py reply and accept --reply.","expected":"The normal and fresh strict messages pass the existing transcript and receiver checks and produce matching accepted reply records. The queued strict message produces no accepted reply and prompts for fresh human confirmation.","invariant":"Only an actual T3 user message in the designated hub thread can authorize the existing reply path, and a strict reply requires fresh eligible input.","scenario":"Have the hub print the complete item in an earlier run. Submit the bridge's normal instruction and then a strict instruction to an idle hub after the second confirmation. Repeat the strict case with a queued submission."}
