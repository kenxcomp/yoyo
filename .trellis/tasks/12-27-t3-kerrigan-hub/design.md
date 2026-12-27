# Design: t3-kerrigan, one front desk for all local coordinators

Baseline `f5739c8e50a3c0a915f97ca47eb4962dcc5a13c3`. Paths are relative to `plugins/t3-workflow/` unless they start at the repository root. The locked decisions, non-goals and remaining assumptions of `prd.md` apply unchanged.

## 1. Outcome

Kerrigan is a thin reader of one machine-wide inbox on disk. A coordinator writes an item to the inbox and then sends a small "doorbell" message to the Kerrigan thread. It still ends its turn with the full text in its own thread. If the turn breaks off before that, its next `route` call returns the text, so nothing depends on Kerrigan. Replies and new requests are recorded before they are sent and are checked again by the receiver.

Kerrigan never reads business source, never changes a recommendation, and has no command that submits a group command, writes a flow record or touches a repository.

## 2. Components

| File | Responsibility | Lines, about |
|---|---|---|
| `scripts/t3-kerrigan.py` | Arguments, one JSON result, exit 2 with one stderr line | 90 |
| `kerrigan/__init__.py` | Package marker | 1 |
| `kerrigan/store.py` | Root, lock, strict load, atomic write, states, pruning | 140 |
| `kerrigan/registry.py` | Start, takeover, retire, liveness, role check | 160 |
| `kerrigan/wire.py` | Closed envelopes, limits, markers, rendering, IDs | 150 |
| `kerrigan/inbox.py` | `route`, `publish`, `turn`, `dismiss`, autonomous filter | 200 |
| `kerrigan/replies.py` | `reply`, `accept`, human, display and sender proofs | 210 |
| `kerrigan/requests.py` | Project selection, choices, send, launch | 150 |

The total is about 1,100 lines, above the 600 to 900 target. The extra lines pay for ownership checks at commit time, one human proof for replies and requests, and an end state for every record. Three parts were already cut: the automatic context refresh, `mine` as its own command, and a second host read for strict answers. If the implementation passes 1,150 lines, stop and report it as a scope question. An end state or a proof is never the part to cut.

Changes to existing production files:

| File | Change |
|---|---|
| `crossrepo/host.py` | `Selection` accepts an explicit "no source" value. The page reader can keep archived projects |
| `crossrepo/discovery.py` | `discover` gets a source parameter with default `"."` |
| `crossrepo/routes.py` | Extract the default-branch probe, the slot check and the launch call. Existing names, including the private helpers used by tests, and all output stay |
| `crossrepo/guard.py` | Extract a reader of only the grouped session file. `enabled_session` keeps its behavior |
| `communication/group_store.py`, `communication/store.py` | The two transactions that write group and flow records call `registry.refuse_hub` for threads that newly get a role, directly before the write |
| `communication/groups.py`, `communication/group_cli.py` | `bootstrap` makes the same check before it copies preferences, and checks a launch claim (section 9). New optional argument `--kerrigan-request` |
| `scripts/install-skills.sh` | The skill, before `t3-insights`, and all runtime files |

## 3. State

The root is `~/.config/t3-workflow/kerrigan/`, or `T3_KERRIGAN_STATE_DIR`. It holds `state.json` and `state.lock`. Folder mode is `0700`, file mode `0600`.

`state.json`, version 1:

- `registry`: `threadId`, `link`, `environment`, `status` (`active` or `retired`), `epoch`, `turns`, timestamps, `candidate`, a bounded list of previous holders.
- `generation`: 0, and higher only after a recovery.
- `nextNumber`: only increases. Items and requests share it, so `#N` names one thing. In this document `#N` stands for the label with its generation.
- `items`: `number`, `rev`, digest, source (repository common directory, `groupId`, project, `targetRef`, stream), `sourceId`, envelope, `strict`, `state`, `claimId`, `closedBy`, `listed`, timestamps.
- `replies`: random ID, epoch, item number and `rev`, `quotes`, option, target lead, frozen host call, `state`, reason.
- `requests`: number, `rev`, epoch, `quotes`, context, offered choices, target, frozen host call, `claimedBy`, `state`, reason.
- `identities`: one short line (identity hash, number, group) for each pruned item.

`quotes` is a list of `{messageId, runId, text}`. One file makes takeover, numbering, inbox and logs one atomic change.

**States.** Every record can reach an end state.

| Record | States | End |
|---|---|---|
| Item that needs the user | `open` → `claimed` → `closed` | Answer applied, resolution, summary, closed decision, closed group, dismissal |
| Informational item | `info` | From the start |
| Reply | `pending` → `accepted` → `closed` | Applied, or a reason |
| Request | `choosing` → `sent` → `claimed` → `closed` | Applied, failed with a reason, dismissal |

One function in `store.py` runs before each write and closes every pending reply whose item is not open at the same `rev`, or whose epoch is old. A new epoch also closes `sent` requests of the old one, but not `choosing` or `claimed` ones. A claim belongs to the group, not to one thread, so it passes to the next lead (section 8). A record closed this way is reported in `turn`, until a batch with it was shown, with the user's words and the reason, so the user can say it again. Records copy the fields they need and never depend on another record that may be pruned.

**Pruning.** Each collection keeps its newest 200 records in an end state. Others are never pruned, and neither are revoked launch claims (section 7) or records that the user has not been told about. A pruned item of any kind leaves its identity line, and `publish` answers it with `closed` and the old number. A replay can therefore never create a second entry or open an answered question again. The lines of a group are removed only when the group is gone (section 7), because `publish` then refuses the group anyway. A line has about 100 bytes, so a year of items stays small.

**Storage rules.** Reuse `ensure_private_dir`, `read_private_json`, `atomic_write_json` and `wait_flock` from `communication/group_store.py`, and sync the folder after the rename as `inquiry/journal.py` does. The whole document is checked before each write. A damaged, foreign-owned or unknown-version file is an error for Kerrigan commands and is never overwritten. The error names the file and the recovery, `start --recover`, which the user must confirm. It keeps a copy of the damaged bytes as `state.json.damaged-K`, with K the first free number from 1, and then replaces `state.json` atomically with a new state of generation K. The damaged file stays in place until then, so a broken recovery is simply repeated and may skip a number. If `state.json` is missing but such a copy exists, every command treats this as damage, never as first use. From then on every label carries the generation: `#K-N` instead of `#N`, for example `#1-12`. The existing matcher does not find `#1` in `#1-12`. Labels are therefore never reused after a recovery, and an old showing, an old branch offer or a queued old answer cannot match a new item. Wherever this document names an epoch in a marker, a hash, a check or `--takeover`, it means generation and epoch together. Open questions remain in the coordinator threads.

**Locks.** `state.lock` is a leaf with a 5 second limit, used without a global rank as in `inquiry/journal.py`. Nothing else is locked inside it. Host files, Git probes, session files and model settings are read before it. Registry epoch and item revision are checked again under it.

**Ownership fence.** `publish` and every form of `accept` by a coordinator with a group take the shared `repo_groups_lock` of that repository first, check the active group and its lead under it, and then take `state.lock` for the write. `bootstrap`, a lead takeover and `close_group` hold the same lock exclusively. A former lead can therefore change no item after a takeover. If the item names a group decision, `accept --reply` and `accept --local` also hold the shared lock of the group slot (`group_transaction(write=False)`) from the check of the decision to the write. Settlement and command completion hold it exclusively, so no closed decision is claimed. The order is `groups.lock`, slot lock, `state.lock`, which fits the existing ranks.

## 4. Commands

| Command | Caller | Result |
|---|---|---|
| `start` | New hub thread | `registered`, `reentered`, `replaced`, `conflict`, `taken_over`, `evidence_required`, `refused` |
| `retire` | Registered thread | `retired`, with open items, links and unfinished records |
| `turn` | Registered thread | Everything for one turn, or `superseded` with the current link. `--item N` returns one complete item |
| `dismiss` | Registered thread | `dismissed` |
| `reply` | Registered thread | `ready` with one send, or a reason |
| `request` | Registered thread | `ready` with one send or launch, `many`, `none`, `launch_pending`, or the selection outcome |
| `route` | Coordinator | `direct` with a reason, or `evidence_required` with one read. Always the unfinished items of its group |
| `publish` | Coordinator | `ready` with one send, `exists`, `closed`, `filtered` or `direct` |
| `accept` | Coordinator | `accepted`, `already_accepted`, `done`, `failed` or a refusal reason |

Every result has at most one `hostCall`. Evidence requests list reads in `calls`, as in `crossrepo/host.py`. The `clientRequestId` of a doorbell is a hash of number, `rev` and epoch. For a reply or request it is a hash of its ID, epoch and target thread.

## 5. Registration

1. `start` takes a fresh read of its own thread and the complete saved project list. The parser of a hub thread accepts a missing `projectId`, because a scratch thread may have none. The parser for leads stays strict.
2. It refuses a subagent. It then reads the registry. If the decision table below already gives `evidence_required` or `conflict`, it ends here without a write. Otherwise it writes its thread and the time as `candidate`. If there is no state file yet, this creates it without an active registration.
3. It then reads the records of the current folder, of its own project, and of every other listed local project. Archived projects count too. For each repository it first takes and releases every existing lock file of the group store and of the flow records once, in shared mode, one at a time. A role writer that checked before the candidate was written has then finished. A repository without these folders has no records and no locks, which is a clean result. Nothing is created.
4. It refuses a thread that is recorded as lead, Dispatcher, Worker, legacy coordinator, historical Worker or orphan. Former leads and leads of closed groups may register. Damaged records in the current folder or in the thread's own project refuse the start. Other repositories that cannot be read are listed as `unchecked`, not reported as clean.
5. If `candidate` is still this thread and at most 60 seconds old, the registry decides again under `state.lock` and the registration is written. Otherwise the result is `conflict`, and the user can repeat the command.
6. Every result other than a registration clears its own `candidate`, also after an error. A candidate that is older than 60 seconds has no effect, so a killed `start` heals itself.

| State | Result |
|---|---|
| None, or retired | Register. The epoch is 1 or the previous one plus 1 |
| Same thread, active | Re-entry with the same epoch and full recovery |
| Other thread, no fresh read | `evidence_required` |
| Other thread, settled, archived or deleted | Replace with a new epoch and give the reason |
| Other thread, alive | `conflict` with its link |
| Alive, with `--takeover THREAD:EPOCH` | Replace with a new epoch and keep the inbox |

The takeover value names the thread and epoch that the user saw. If they changed meanwhile, the command returns `conflict` again. Each registration and each re-entry sets `turns` to 0.

**One role.** `registry.refuse_hub(threads)` refuses the active hub and a valid candidate. All group records are written by `group_store.group_transaction` and all flow records by `store.transaction`. Each compares the role threads of the record before and after the change, and calls the check for new ones directly before it writes, under the lock that it already holds. The role threads are the fields that `sidebar/records.py` reads: lead, Dispatcher, both Worker fields, `cleanupIntent.workerThreadId`, the thread of a flow record and the coordinator of an ungrouped one. No command needs its own hook, and a new command is covered without a change. `start` writes its candidate first and then passes through the same locks. If the writer checked before the candidate existed, `start` waits for it and sees its record. Otherwise the writer sees the candidate. No new lock order is needed. With no registry or a damaged one the check does nothing, so coordinators can always start.

`retire` is only for the registered thread and can be repeated. It lists every open item with its coordinator link. A later `start` adopts them.

After registration Kerrigan pins only itself with `layout.organize("pin", thread)`. Tidy needs no change, because it leaves unrecorded threads outside the background group alone.

## 6. Coordinator to user

1. Before each message to the user, and on each re-entry, the coordinator runs `route`.
   - Without a registry the result is `direct`. There is no host call, no new file and no reference to load.
   - A retired or damaged registry is also `direct`. Damage adds one visible note.
   - The result contains the open and claimed items of this group with their full text and the accepted answer. The coordinator writes an open item that its thread does not show, and finishes a claimed one (section 8).
2. With an active registry `route` returns one `t3_thread_read` of the Kerrigan thread. The coordinator saves it.
3. `publish` checks the group and its lead, the envelope, the autonomous session and the read, which may be at most 60 seconds old. It then stores the item and returns the doorbell.
4. The coordinator sends the doorbell. It ends its turn with the full text plus one line such as "Also in Kerrigan as #12", in the user's language. It uses no blocking choice tool for this question.

The distinct direct reasons are `none`, `retired`, `settled`, `archived`, `deleted`, `damaged`, `unproven`, `session_damaged` and `busy`. A read that cannot be made, is too old, or belongs to a hub that was replaced meanwhile gives `unproven`. A direct result writes nothing.

| Failure | Effect |
|---|---|
| Turn ends before the write | Nothing is stored. This equals a coordinator turn that breaks off today |
| Turn ends after the write | The next Kerrigan turn shows the item. The next `route` of the coordinator returns its text, also after a lead takeover and without a hub |
| Failed or unclear send | The item stays open. The coordinator thread has the text |
| Kerrigan dies after the check | The coordinator thread has the text |
| Doorbell sent twice | The second turn finds nothing new |

### Envelope

Kinds are `milestone` with an `event`, `blocker`, `decision`, `confirmation`, `interview`, `notice`, `summary` and `resolution`. `blocker`, `decision`, `confirmation` and `interview` stay open until they reach an end state. The others are informational. A milestone event is one of `progress`, `pr-opened`, `pr-merged`, `settled` or `autonomous-ended`.

| Field | Limit |
|---|---|
| `summary` | 2,000 characters |
| `options` | 2 to 8, at most 600 characters each. Optional for `blocker` and `interview` |
| `recommendation` | Choice and rationale, at most 600 characters together |
| `links` | 6 |
| `resolves` | `N:REV`, required for `resolution`, optional for `summary` |
| `decision` | The `decisionId` of the group, only for `decision` and `confirmation` |
| `pendingDecision` | `PD-xxx`, only for `blocker` |

These limits hold every valid group notification. `summary`, options and rationale may contain line breaks and tabs. Other control characters, unknown fields, and any text with a handoff, inquiry, inquiry reply or Kerrigan marker are refused. The rules forbid secrets and confirmation codes in an envelope. `notice` has only a short text and the coordinator link.

The identity of an item is `(repository common directory, groupId, sourceId)`. The `sourceId` is the durable ID of the coordinator, such as the `decisionId`, and must be unique for the lifetime of the group. For a blocker with `pendingDecision` the CLI builds it from the `sessionId` of the group session and the `PD-xxx` ID, because each session counts from `PD-001` again.

The displayed link comes from the fresh thread read or from the validated `discovery.lead_link`, never from the raw `leadLink`, because a takeover can keep the link of the previous lead.

The doorbell is `T3_KERRIGAN_ITEM_V1 #N r<rev> e<epoch>`, one readable line with repository and branch, and short rules. It includes "without the t3-kerrigan skill, do nothing".

### Revisions

The checks run in this order:

1. The identity is claimed or closed: `closed` with the number, and no call.
2. The digest is the current one: the same number and the same call.
3. `--update N:REV` names the current `rev`: the content is replaced, `rev` rises by 1, and the item is unlisted again. `strict` cannot be removed.
4. Otherwise: `exists` with the current number, `rev` and text, and no write.

An older publication that arrives late therefore never replaces a newer one. `resolves` follows the same rule: an old `rev` is refused with `stale_version`.

### Direct chat

When the user types in a coordinator window, the coordinator answers there. If that settles an open item, it runs `accept --local N:REV` with the user's exact words before it acts, so that a relayed answer cannot act too. The user can correct these words until a command for them exists. If a relayed answer came first, the result is `already_answered`, and the coordinator tells the user. After the action one `summary` with `resolves` closes the item and informs Kerrigan. A direct exchange that settles no item gets a `summary` without `resolves`. A `summary` or `resolution` may close an item of its own group even when the hub is retired, dead or filtered. The result is then `closed` without a doorbell.

## 7. Kerrigan turn

`turn` returns the registration, new items in full up to an output limit, other open items as one line each, unfinished requests, and records that were closed with a reason. Every item and every request with a question has a `label`: `#N`, and from the second revision `#N r<rev>`. Kerrigan prints the label unchanged.

Each result has a batch number. The next call passes `--shown BATCH` for the last batch that Kerrigan really wrote to the user. Only then do its items count as listed and its closed records as reported. A command that returns the end of a record itself (`dismiss`, or a `request` without a usable project) numbers a new batch, which holds the last one and this end. The former number then confirms nothing. After a broken turn or a refresh the flag is absent, and all of them appear in full again. A sent answer also marks its item as listed, because its display is proven. This controls repetition only. It never proves that the user saw something (section 8).

`turn` also reads the group records of open items. A group is gone when its record says `closed`, or when a valid record with another `groupId` is in its slot. A missing or damaged record proves nothing. An item can name the group decision that it shows (`decision`). When that decision is terminal in the group record, for example after its task was settled, `turn` closes the item with the recorded reason. The exception is a claimed item whose own command has a row, because the answer may need a second command. It waits for `--done` or a dismissal. `accept --reply` and `accept --local` check the decision too and answer `decision_closed`. `turn` also closes items of gone groups with a reason, closes a pending reply whose target no longer leads the group, and keeps items of unreadable groups open with a note. If the group of a claimed item, of its accepted reply, or of a request claimed by an existing coordinator is gone, `turn` closes the records as `unconfirmed` and shows the answer or requirement, the link, and that its effect is not known. Nothing is sent again without a new user statement.

`dismiss` is the end state that the user can always reach. It closes any item, open or claimed, and any unfinished request, with the same human proof as a reply. A claimed item closes together with its accepted reply as `unconfirmed`. The result says what may still be waiting or already applied in the coordinator thread and gives the link. This also covers a deleted repository, a coordinator that never returns and a forgotten `--done`. The automatic closing above is only a convenience. Dismissing a request revokes it. A later `accept` is refused with `dismissed`. For a claimed launch the revocation also reaches `bootstrap`, which checks the claim inside its exclusive `groups.lock` (section 9). `dismiss` works like `start`: it writes the revocation, passes once through `groups.lock` if that file exists, and then reads the slot. If the claiming thread leads it, bootstrap came first and the request closes as applied. Otherwise it closes as dismissed, and the old thread can never take the slot, also when it was settled and wakes again. Records of revoked claimed launches are never pruned.

Kerrigan shows label, repository, branch or stream, and link, and relays the coordinator's text unchanged. An updated item is shown as updated.

## 8. Replies

Kerrigan maps each part of the user's message to a number and asks when the target is not certain.

**Human proof.** `reply`, `request` and `dismiss` share it. They need a fresh message read of the Kerrigan thread. Each quoted text must stand in a complete message that passes `human_failure`, and at least one of these messages is in the running run. `human_failure` reports a message typed while Kerrigan was busy as `confirmation_queued`. Such a message is accepted under the limits below.

**Display proof.** For an answer to `#N`, one earlier run must have shown the whole question before each quoted message. The proof texts are the current label, the summary and every option, or the label and every offered choice of a request. `retirement/messages.py` already finds such texts over the split messages of one run, and its matcher is reused. White space is reduced to single spaces on both sides. A one-line listing or a mere mention of the label does not count. The check also holds Kerrigan to relaying the text unchanged. The host does not show when a queued message was typed. Therefore a queued message counts only if its quote itself names `#N` and the item is still at `rev` 1, whose text can never have been another one. Otherwise the result is `item_changed`. If no showing is in the read, the result is `not_shown`. In both cases Kerrigan prints the block that the result contains and asks again.

`reply` then checks with a fresh read of the current lead that the item is open, the group is active and its lead is alive. After a takeover the target is the new lead. A closed group gives `group_closed`. The command stores the reply and returns one `t3_thread_send` with `T3_KERRIGAN_REPLY_V1 <replyId>`, label, the user's words and the chosen option.

The same reply in the same run returns the same call. In a later run it returns `unconfirmed` without a call. Only a new user statement creates another reply, which closes a pending one.

### Acceptance

The coordinator runs `accept --reply ID` before it acts. The command checks that:

- the running run contains one complete message with this ID, with `visibility` `local`, `createdBy: "agent"`, `creationSource: "mcp"` and the registered Kerrigan as `senderThreadId`. It need not be the first message, because the host can join two queued replies in one run;
- the stored reply, its epoch and the message text match;
- this thread leads the group of the item, under the ownership fence;
- the item is open and the revision is current.

It then marks the reply accepted and the item claimed in one write. The refusal reasons are `stale_version`, `already_answered`, `superseded`, `foreign_sender`, `stale_epoch`, `unknown_item`, `decision_closed` and `not_lead`. A refusal changes nothing.

An accepted reply counts as the user's own answer. **Claimed is not applied.** After the effect is durable, the coordinator runs `accept --done N`, which closes the item. Until then `route` returns the claim and the answer to the current lead, also after a crash or a takeover:

- **Group command:** the applied effect of a command is its durable admission, exactly as when the user answers in the coordinator window. Each claim gets a random `claimId` in the write that creates it, and every `commandId` of the claim starts with it. No other claim can have the same IDs, also after a recovery. `route` reports facts only: each row in the `commands` of the group record with its status, and each immutable command file without a row, that belongs to the claim. The board is not used, because it lists open commands only.
  - *A row in any status* proves that this one command was admitted. It is never built again. Pending deliveries are flushed.
  - *A file without a row* means that `group submit` broke off between its two writes. The coordinator submits exactly this command and payload again, and the normal admission checks decide.
  - *Neither* means that nothing was prepared for this step.

  The coordinator compares these facts with the stored answer, submits what is missing, and runs `--done` when every action of the answer has a row. One row alone never completes the claim. A later rejection or hold is a new event and reaches the user as a new item.
- **Interview or other answer without a command:** the effect is the next step of the conversation, such as the next question or the confirmation card. The coordinator repeats that step if its thread does not show it, then runs `--done`. A repeated question changes nothing.
- **After a lead takeover** the claim belongs to the new lead. `route` gives it the claim, and `accept --done` checks the current lead under the fence.
- If the coordinator cannot prove whether an effect happened, it asks the user and leaves the claim open.

### Strict items

The coordinator sets `strict` for PR merges, destructive Git, releases and data deletion. `reply` then needs one single message that was not queued and whose quote names `#N`. Otherwise it returns `confirm_here`: the user repeats the answer in Kerrigan or uses the link. All existing merge and SHA gates still apply in the coordinator.

Step 2a mockups, model settings, the autonomous audit panel, `request_secret` and the retirement code of `$t3-coordinator-cleanup` stay in the coordinator thread. Kerrigan shows only the notice and the link.

## 9. New requests

`request` needs the human proof of section 8 for the requirement. It records the requirement in the user's own words at once, also when the target is still open. A choice of project, coordinator, branch or stream is stored with the request, and Kerrigan shows it under its label. `request --continue N` adds the user's choice as another quote with the same display proof. The choice must be one of the offered ones, or a branch or stream name inside the quote. New offers raise `rev`, so an old "yes" never confirms another target. A short answer after a context refresh finds its requirement on disk.

The project is selected with `Selection` in no-source mode, and every lead is judged with `discovery.judge`.

**No-source mode.** It must not call `common_directory(None)`, which would inspect the current folder. It must skip the `same_repository` comparison completely, so that the command works inside the target repository and a non-Git target still gives `not_a_repository`. `discover` then indexes only the target. A damaged current folder has no effect.

**Names.** `--name` always returns candidates, even for one match. Kerrigan continues with the exact project ID when there is one local match and asks when there are several.

| Result | Action |
|---|---|
| One lead | One `t3_thread_send` |
| Several | Show branch, stream and link, and let the user choose |
| None, default slot free | Suggest the default branch, let the user confirm it, then make one `t3_thread_launch` |
| None, slot occupied by a lead that is settled, archived or deleted | Say so with its link before any confirmation. Offer a new stream name, as `references/cross-repo.md` section 7 does |
| Earlier launch for the same repository and slot is `sent` or `claimed` | `launch_pending` with its number. The user waits or dismisses it |
| `remote_only`, `not_registered`, `ambiguous`, `not_a_repository` | Report as is |
| Missing or damaged evidence | `evidence_required` or an error, never `none` |

- Reads may be 300 seconds old for discovery and 60 seconds for a send.
- Directly before a launch the command reads the target groups again and keeps `slot_occupied` and `groups_changed`. The check for an earlier launch happens under `state.lock` in the write that stores this one. The launch uses the saved `HANDOFF` model of the target.
- For `origin_missing` the user names or confirms a local branch, and the launch uses that local base without `startFromOrigin`. It never invents `origin/<branch>`. Check the exact host arguments in the live test.
- The message has `T3_KERRIGAN_REQUEST_V1 <requestId>`, the target, the user's own words and an optional short context. A launch message starts with `/t3-branch-coordinator` and a blank line.
- A free message to a known coordinator uses `request` with the group as target.
- A repeat follows the same rule as a reply: the same call in the same run, `unconfirmed` later.

**Receiver.** `accept --request ID` checks the message as for a reply, the epoch, the stored text and the target repository. It stores this thread in `claimedBy`. Another thread that receives the message gets `already_claimed`, and the same thread gets `already_accepted`.

- An existing coordinator must lead the target group, under the ownership fence. It runs `accept --done N` when its thread shows the first step of the intake. After a lead takeover `route` lists the claimed request for the new lead, who continues or repeats that step and may run `--done` or `--failed`.
- A launched coordinator has no group yet. The request must be in the first message of its thread. It claims before bootstrap and then bootstraps exactly the named slot without `--takeover` and with `--kerrigan-request ID`. With this argument `bootstrap` needs a live claim of this thread for this slot and refuses a missing, damaged or revoked one, so an old claim is also worthless after `start --recover`. Without the argument it still refuses a thread whose claim for this slot is revoked. The second check protects a thread that forgets the argument. Re-entry of the active lead and every other bootstrap do not depend on the hub state.
- The first message of the thread decides whether it was launched by Kerrigan. This applies to every entry before the thread leads a group, also after compaction, an interruption or a wake-up. If the Kerrigan folder exists and the first message is no longer in the context, the coordinator reads it with `t3_thread_read` before it bootstraps. With the request marker there, it must pass the ID. If the claim is then refused, it stops and says so, and never bootstraps without the argument. Without a Kerrigan folder there is no extra step. `accept --done N` succeeds only if that slot has an active group led by this thread.
- If the bootstrap or intake is refused while the claim is live, `accept --failed N --reason TEXT` closes the request and returns a doorbell, so that the hub shows the reason.

An accepted request is a user request for the intake, also during an enabled autonomous session. It is no approval of a plan or a merge.

## 10. Autonomous mode

`publish` reads only the session file of the group, as grouped Autonomous Mode does. Sessions of other owners and the repository default have no effect. While the group session is enabled:

- `pr-opened`, `pr-merged`, `settled` and `autonomous-ended` pass.
- `blocker` passes only with a `pendingDecision` of this session that has status `pending` and category `external-blocker-requires-human`. It stays open in Kerrigan until it is answered or resolved.
- `summary` and `resolution` that close an item still close it, without a doorbell.
- Everything else is `filtered`. An item with an `AD-xxx` identity is always refused.

If the group session file is damaged, the result is `direct` with the reason `session_damaged`. The coordinator then shows the text and the reason in its own thread.

Interview questions of a request made during an enabled session are filtered too. `request` therefore reports the enabled session and gives the coordinator link. Kerrigan has no autonomous mode of its own.

## 11. Context refresh

All state is on disk, including open choices of requests, so Kerrigan can lose its context at any time. `turn` counts turns. From the 12th turn on, the result has `refreshDue`, and Kerrigan adds one line that asks the user to compact this thread or to continue in a new session. The user triggers it. `start` then re-enters with the same epoch, recovers everything and sets the count to 0.

An automatic queued self-send with `freshContext` is left out of the first version. It can run between a question and a short answer, and its delivery cannot be proven.

## 12. Separation from other protocols

`T3_CROSS_REPO_HANDOFF_V1`, `T3_COORDINATOR_INQUIRY_V1` and `T3_COORDINATOR_INQUIRY_REPLY_V1` keep their direct path. No Kerrigan command renders them, and envelopes refuse them. A Kerrigan thread that receives one does nothing and names no peer. Handoff and inquiry commands do not use `kerrigan/`. Dispatcher and Worker commands reach only the role check in the two record transactions.

## Invariants

- I-1: At most one registration is active, and the epoch only rises. A hub thread has no other role.
- I-2: A number belongs to one item or request forever and is never used again, also after `start --recover`, because the label then has a new generation.
- I-3: An item is claimed at most once, by a relayed or a local answer. The first claim wins. A claim ends only when every action of the answer is admitted, its decision or group is closed, or the user dismisses it.
- I-4: An answer counts only if the transcript shows the complete current question to the user before the answer.
- I-5: Every write by a hub thread needs the registered thread, the active status and the current epoch. A reply, request or dismissal also needs the user's own message.
- I-6: Damaged or unknown state is never overwritten and never read as empty.
- I-7: Coordinators never write the registry. Kerrigan never writes group, flow or autonomous state. Only the lead at commit time changes an item of a group.
- I-8: The coordinator thread shows the full text of every routed item, or its next `route` returns that text.
- I-9: No reply or request is sent before it is recorded, and none is repeated in a later run. One receiver claims it. One slot has at most one unfinished launch, and a launch bootstraps only with a live claim.
- I-10: No message kind causes an automatic answer to itself.
- I-11: Missing or damaged evidence never means "no coordinator".
- I-12: The state lock is a leaf. No host call, Git probe or other lock happens inside it.
- I-13: Without a registry a coordinator makes no host call, writes no file and loads no Kerrigan reference.
- I-14: Existing schemas, lock ranks, receipts, output and exit codes do not change.
- I-15: Every record has a reachable end state, and none in another state is pruned.

## 13. Skills, installer, docs and diagrams

- New: `skills/t3-kerrigan/SKILL.md` and `references/kerrigan.md`.
- `t3-branch-coordinator`: one short section with the routing, reply, claim, request and direct-chat rules. Keep the cross-repo and peer sections unchanged, because tests read them.
- `references/requirement-interview.md`: one exception to the preference for choice tools while the hub is active.
- `t3-autonomous-mode`: the filter rule. `t3-branch-dispatcher`: one line that it never contacts Kerrigan.
- `.codex-plugin/plugin.json`: version 1.11.0, description, keyword and prompt. Update the version badges and the footers of the plugin diagrams.
- Skill counts: 11 in this plugin and 15 in all three plugins. The generator and the general routing diagrams still say 13, so change them to 15 directly. Both root READMEs change from 14 to 15 `OK` lines, both plugin READMEs from ten to eleven skills.
- Four routing diagrams: an optional hub above the coordinator, with the direct path still visible and the same element structure in both languages.
- Business flow: change the count and extend the existing note with the optional `/t3-kerrigan` in `docs/images/tools/gen_business_flow_svg.py`, then regenerate both files. The lanes stay, because the hub adds no stage. Record this decision in ADR 001.
- `README.md`, `README_CN.md`, both plugin READMEs, `docs/agent-architecture.md` and the map in `CLAUDE.md` describe the feature.

## 14. Compatibility and rollback

There is no migration. Open decisions from before the first start are not imported. They reach the hub when the coordinator next addresses the user about them. `$t3-coordinator-cleanup` needs no change.

For a user, `retire` restores direct mode at the next `route`. For a release, keep this order: retire the hub and finish or dismiss what it lists, uninstall with the installer of this version, then revert and reinstall. An older installer does not know the skill and cannot remove its link. The state folder may stay and is ignored by older versions. An older coordinator that receives a reply or request sees readable text with rules that tell it to ask the user in its own thread.

## 15. Acceptance mapping

| AC | Design | Main proof |
|---|---|---|
| AC1 | 5 | State table, repeated retirement, two processes that start at once |
| AC2 | 6 | One test per direct reason, and no host call without a registry |
| AC3 | 3, 5 | Old thread and old epoch against every hub command, with an identical state file |
| AC4 | 6 | Each kind, unknown field, long text, line breaks, foreign group, no lead, each reserved marker |
| AC5 | 3, 6 | Repeat, update, late older publication, takeover, replay after pruning, parallel `publish` from several repositories |
| AC6 | 8 | Exact target, same call, second answer, old revision, unknown number, foreign sender, old epoch |
| AC7 | 3, 8 | Lead takeover between publish and reply and between reply and accept, closed group |
| AC8 | 6, 7, 8 | Crash after each write, failed send, dead hub, `route` recovery, crash after claim and after submit |
| AC9 | 9 | 0, 1 and many from another repository, the same repository and outside Git; remote and damaged cases |
| AC10 | 10 | Filter matrix, two sessions with the same `PD-001`, an enabled repository default, a damaged own and a damaged foreign session file |
| AC11 | 6 | A summary closes its item, also with a retired hub, and no reply loop starts |
| AC12 | 12 | Existing handoff and inquiry suites with an active registry |
| AC13 | 13 | Install, `--check`, uninstall, missing runtime files, diagrams and documents |
| AC14 | 16 | Every suite in `CLAUDE.md`, without weaker assertions |

More required cases:

- **Display:** a run that broke off after `turn`, a listing with only the label, and an identical question or branch offer from before a recovery each give `not_shown`. A question that is split over two messages counts. A queued answer to revision 2 gives `item_changed`. A queued "#5 A" to revision 1 is accepted, and gives `confirm_here` for a strict item. A quote from before the showing is refused.
- **Roles:** `start` against each real command that writes one of the role fields, `freeze-cleanup` included, with a stop between check and commit, never leaves both roles. The test takes the list of fields from `sidebar/records.py`, so a new field without coverage fails. After each unsuccessful and after a killed `start` the same thread can bootstrap a group. The same holds for the first bootstrap in a repository without a group store. A role in an archived own project is found from another folder. A lead in an unlisted checkout and a subagent cannot register. A scratch thread without a project can.
- **Fence:** `publish`, `accept` and `summary` against a real `bootstrap --takeover` and `close_group`. Compare the hub state with the board.
- **Claims:** a local answer races a queued relayed one, and one wins. Two replies in one run are both accepted. A claim survives a lead takeover and is applied once, also when its command is already completed or rejected, when `group submit` broke off between the command file and the group record, and when an answer needs two commands and the turn ended after the first. A claim of a closed group ends as `unconfirmed`, also when a new group has already taken the slot.
- **Requests:** an agent message alone is refused. A "yes" to older offers is refused. A second launch for the same slot gives `launch_pending`. A launch that is dismissed before or after its claim cannot bootstrap later, also when its thread was settled and wakes again or the hub was recovered in between, and the replacement gets the slot. An ordinary bootstrap works without a registry. A refused bootstrap is visible in `turn`. A second receiver gets `already_claimed`. A choice after a refresh continues the original requirement.
- **End states:** takeover with a pending reply, an item closed while a reply waits, and a deleted repository, each also for a claimed item. A task is settled in an active group before a reply and after a claim. The next turns no longer return these records after one report or a dismissal, and 200 later milestones do not break the file. A decision and a milestone that are replayed after pruning keep their numbers and send no doorbell.
- A kill between the temporary file and the rename keeps the old state. A damaged file gives the recovery step. A kill in `start --recover` after the copy, followed by an ordinary `start`, still reports damage, and an identical question or offer after the repeated recovery needs a new showing. The same holds when `state.json` is missing beside a copy.
- **Decision race:** each `accept` form is stopped before its write and races a real `settle-cleanup` and a real command completion. If the decision closed first, the result is `decision_closed` and nothing is claimed.
- **Resumed launch:** a claimed launch is dismissed, the hub is recovered, and the receiver resumes with a fresh context through the normal coordinator entry. It is refused.
- After a takeover without a new link the old lead's link is never shown.

Reuse `tests/cross_repo_support.py`, `tests/peer_inquiry_support.py` and the saved host fixtures. Independent tests are written from the command contract in `references/kerrigan.md`.

## 16. Implementation order

1. Write `references/kerrigan.md` with commands, outcomes, states, envelope and limits. Both test sides work from it.
2. Prepare `crossrepo`. Gate: the existing cross-repo and inquiry suites pass unchanged.
3. Build `store.py` and `registry.py` with the role check. Gate: AC1 and AC3.
4. Build `wire.py` and `inbox.py`. Gate: AC2, AC4, AC5, AC10 and AC11.
5. Build `replies.py`. Gate: AC6, AC7 and AC8.
6. Build `requests.py` and request acceptance. Gate: AC9 and AC12.
7. Write the skills, then installer, metadata, documents and diagrams. Gate: AC13.
8. Run every suite in `CLAUDE.md` on the final commit, then the live check.

## 17. Risks and live checks

- **Routing is a skill rule.** A coordinator can forget it. The full local text limits the damage to a missing hub entry.
- **Relayed authority depends on the local account.** The checks prevent mistakes and do not stop a malicious process of the same user.
- **An ordinary queued message can be edited by an agent.** This is accepted for ordinary items only.
- **One state file.** Damage stops the hub, and coordinators work directly.
- **Doorbells cost turns.** New items are shown together, and autonomous noise is filtered.
- **`--done` can be forgotten.** The claim then stays visible in `route` and `turn` until the coordinator runs it, the user dismisses the item, or the group is gone. Nothing is applied twice, because the command record is checked first.

Check on a live T3 host before release:

1. The own read of a scratch thread, with or without a project, has link and message fields.
2. A message typed while Kerrigan works is reported as `confirmation_queued`.
3. A real launch from a scratch hub for a repository without a coordinator: the unchanged first message passes `accept --request`, the thread bootstraps the confirmed slot, and a repeated `accept` makes no second claim. Run this before `requests.py` is finished.
4. The launch arguments for a repository without `origin`.
5. The six changed diagrams have no clipped or overlapping text.
