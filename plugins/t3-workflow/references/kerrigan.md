# Kerrigan, one front desk for all local coordinators

Kerrigan is one optional thread per machine and OS account. It shows the user what every local `t3-branch-coordinator` has to say, and carries answers and new requests back. `scripts/t3-kerrigan.py` keeps the registry and the inbox on disk under `~/.config/t3-workflow/kerrigan/` (or `T3_KERRIGAN_STATE_DIR`).

- A coordinator writes an item to the inbox, then sends a short doorbell. It always shows the full text in its own thread too, so nothing depends on Kerrigan.
- Kerrigan relays text unchanged. It reads no business source, gives no opinion, and commands no Dispatcher, Worker or repository.
- Cross-repo handoffs and peer inquiries never pass through Kerrigan.
- Without an active Kerrigan every coordinator speaks to the user directly.

The CLI never calls T3. It reads saved host results and prints the calls that the agent makes.

## 1. Output, evidence and labels

Every command prints one JSON object on one line with a text field `outcome`. Exit 0 is a determined outcome. Exit 2 is an error: stdout is empty, and stderr has one line that starts with `t3-kerrigan:`. A result has at most one `hostCall`, `{"tool", "args"}`, which the agent makes once and unchanged.

`evidence_required` has `calls` (read-only host calls) and `missing` (`{threadId, reason}`, reason `read`, `stale` or `link`, or `{projectId, reason}`, reason `full_identity`). Make the calls, save the results and repeat the command.

| Option | File content |
|---|---|
| `--read THREAD=FILE` | One `t3_thread_read` result of that thread. Repeatable |
| `--own-read FILE` | The newest page of the caller's own thread, read with `limit: 100`, `maxCharsPerItem: 20000` and `runLimit: 50`. For older pages a JSON array of `{"requestedCursor", "page"}`, newest first |
| `--projects FILE`, `--environment-links FILE`, `--linked-projects ENV=FILE` | As in [cross-repo.md](cross-repo.md), section 2 |
| `--quotes FILE` | `[{"messageId": "…", "text": "…"}]`, 1 to 10 literal parts of the user's own messages in this thread |

`--own-read` is a new read in each run. The age of a file is its modification time. Reads for discovery may be 300 seconds old, all others 60 seconds.

**Epoch.** Every registration has an epoch text `G-E`, for example `0-3`. `G` rises when a damaged state was recovered, `E` with each new holder. Hub commands take it as `--epoch`.

**Labels.** Items and requests share one sequence. The label is `#N`, from the second revision `#N rR`, and after a recovery `#G-N` or `#G-N rR`. Wherever a command takes `LABEL`, `12`, `#12` and `#12 r2` are accepted. A revision in it that is not the current one is refused as `stale_version`. A command that needs a revision takes `N:R`, for example `12:2` or `1-12:2`.

## 2. Hub commands

`start` needs no `--epoch`. For every other hub command, a thread that is not the active registered thread with this epoch gets `superseded` with `current` (`{threadId, link}` or null) and changes nothing.

### `start`

```text
start --thread THREAD --projects FILE --read THREAD=FILE [--read OLD=FILE] [--takeover THREAD:EPOCH] [--recover]
```

| `outcome` | Meaning |
|---|---|
| `registered` | First registration, or the former one was retired |
| `reentered` | The same thread again, same epoch |
| `replaced` | The former thread was `settled`, `archived` or `deleted` (`reason`) |
| `taken_over` | A live holder was replaced after `--takeover` |
| `conflict` | A live holder exists: `current` with `threadId`, `epoch` and `link`. Show the link and ask the user. After an explicit yes run it again with `--takeover THREAD:EPOCH` from this result |
| `evidence_required` | A read of the own thread or of the current holder is missing |
| `refused` | `reason` is `subagent`, `role` (this thread is a coordinator, Dispatcher or Worker, see `roles`) or `records_damaged` |

A successful result has `registration` (`threadId`, `link`, `environment`, `epoch`, `status`, `turns`), `unchecked` (repositories that could not be read, which is not the same as clean), and for a scratch or project thread `hostCall` with one `t3_thread_organize` that pins this thread. All open items stay.

A damaged state is exit 2, and the message names `start --recover`. Use `--recover` only after the user agreed. It keeps the damaged file as `state.json.damaged-K` and starts a new generation. The result has `recovered: {"generation", "backup"}`. Open questions are then only in the coordinator threads.

### `retire`

```text
retire --thread THREAD --epoch EPOCH
```

`retired` with `open`, `unfinished` requests and `closed`, as `open`, `requests` and `closed` in `turn` and always complete. Print all three. It can be repeated. Coordinators are direct from their next message on.

### `turn`

```text
turn --thread THREAD --epoch EPOCH [--shown BATCH] [--refresh TOKEN] [--own-read FILE] [--item LABEL]
```

Run it first in every turn. `outcome` is `turn`, or `evidence_required`, which changes nothing:

- `items`: new or changed items. `text` is the block to print unchanged.
- `open`: unfinished items that are not in `items`, one `line` each, also one whose block waits for a later page. With `replyId` and `quotes`, an answer was sent and the coordinator has not accepted it yet.
- `requests`: unfinished requests with `label`, `state`, a `line` with the start of the user's words and, when a choice is open, `text`.
- `closed`: records that ended with a `reason`, with the user's words when there were any.
- `more: true`: the output is full. Another `turn` with `--shown` returns the rest of `closed` and `items`.
- `notes`: lines for the user, for example that the group of an item cannot be read now. Its items stay open.
- `batch`: pass it as `--shown` in the next turn, only when you really printed these `items` and `closed` records. Without it every turn returns them again. `dismiss` and a `request` that ends at once (`remote_only`, `not_registered`, `not_a_repository`) also return a `batch`. It stands for the result together with the batch before it, whose number is then no longer valid.
- `receipt`: next to each `batch` that has `items` or `closed` records, one line `[kr <batch number> <8 hex digits>]`. Print it unchanged as a line of its own after all entries of the page and before the next command, under the same condition as `--shown`. It is the same statement, kept in the visible thread, where a refresh cannot remove it.
- `refreshDue: true` from the 12th turn on: the next new doorbell clears the context of the hub. The user has nothing to do.

**What confirms a page.** `--shown` with the current `batch`, or a usable `--own-read` in which an answer of this thread has the receipt of the current batch as a line. Either one is enough, with or without a token. `dismiss` and `request` look for the receipt in their own read too. When they find it, their `batch` holds only the new end. A page without a confirmation comes again as a whole.

**Refresh.** When the count is 12 or more, and a version with refresh support counted the latest turn, `publish` and `accept --failed` return a new doorbell with `freshContext: true` and a token. After a turn of an older version they return the normal doorbell, because that version could not confirm the refresh. So right after an upgrade the refresh comes one doorbell later. The fresh doorbell is queued, and starts a new session in the same thread. The message has the first command, `turn … --refresh TOKEN --own-read FILE`. The turn that proves the token uses it up and sets the count to 1. The proof is that this doorbell began the running run, and that no turn was counted since.

| Evidence | Result |
|---|---|
| Pending token without a read, or with one that does not reach the start of the running run | `evidence_required`. Read once more. If that does not help, run `turn` without both options |
| `--own-read` is stale or missing | `evidence_required` |
| `--own-read` is malformed or shows no running run | Exit 2. Run `turn` without both options |
| An older version, which does not know these options | Exit 2. Run `turn` without both options, which checks the epoch. Never run `start` for this: it would open a closed hub again |
| Pending token, not proven | A normal turn. The token stays pending, and the next new doorbell is fresh again |
| Unknown or used token | A normal turn. It needs no read |

`publish` never changes the count, so a doorbell that was never sent loses nothing. `start` sets the count to 0. Run it after a manual `/compact` or `/clear`, when the user writes to the hub, then `turn --own-read FILE`. Never run `start` because a message arrived: it checks no epoch and could open a closed hub again. When `superseded` names this same thread as `current`, the doorbell is older than the registration. The hub stops, and the user can ask to continue Kerrigan. The inbox stays, and the next new doorbell has the current epoch.

`items`, `open` and the `requests` with a coordinator have its `link`, `groupId` and `project`. `request --project ID --group ID` takes the last two.

`--item LABEL` gives `outcome: item` with one complete `text`, and counts nothing. It answers a display request of the embedded view.

### `reply`

```text
reply --thread THREAD --epoch EPOCH --item LABEL --quotes FILE --own-read FILE [--option N] --read LEAD=FILE
```

`--option` is the 1-based number of the chosen option. `ready` has `replyId` and one `t3_thread_send`.

| Other `outcome` | Meaning |
|---|---|
| `unconfirmed` | This reply was ordered in an earlier run. Send nothing. Ask the user before a new one |
| `not_human` | A quote is not a complete message part that a human typed here, or none is from the running turn. `reason` |
| `not_shown`, `item_changed` | The user has not seen this version before the answer. Print `text` and ask again |
| `confirm_here` | A strict item needs one fresh message that names the label. Print `text`, which has the link |
| `already_answered`, `closed`, `decision_closed`, `group_closed`, `unknown_item`, `stale_version` | Nothing to answer. Tell the user |
| `lead_inactive` | `reason` and `link`. The coordinator thread takes no work |

The same command again in the same run gives the same call.

### `request`

```text
request --thread THREAD --epoch EPOCH --quotes FILE --own-read FILE [--context FILE]
  --projects FILE (--project ID | --path PATH | --name NAME) [--environment ENV] [--environment-links FILE]
  [--linked-projects ENV=FILE]... [--group ID | --branch BRANCH [--stream NAME]] [--read THREAD=FILE]...
request --thread THREAD --epoch EPOCH --continue LABEL --quotes FILE --own-read FILE
  --projects FILE [--choose N | --branch BRANCH [--stream NAME]] [--read THREAD=FILE]...
```

The quotes are the requirement in the user's own words. It is stored at once. `--context` is a text file of at most 1,000 characters. `--group` addresses one known coordinator, and `--branch` narrows the search. Every result has `label`.

| `outcome` | Next step |
|---|---|
| `ready` | Make the call: one `t3_thread_send` to a coordinator, or one `t3_thread_launch` of a new one. `autonomous: true` means that its questions stay in its own thread, so show `link` |
| `many` | Several candidates. Print `text` and let the user choose |
| `none` | No coordinator. Print `text`, which offers the default branch. The user confirms it or names another |
| `slot_occupied` | The slot belongs to an inactive lead (`link`). Print `text` and ask for a new stream name |
| `ambiguous` | Several projects. Print `text` and let the user choose |
| `evidence_required` with `full_identity` | The name can still mean another project. Add each `t3_project_read` answer to the project listing as in [cross-repo.md](cross-repo.md), section 3, and repeat the command with the same quotes. The request stays open |
| `launch_pending` | `pending` is the label of an earlier launch for this slot. Wait for it or dismiss it |
| `remote_only`, `not_registered`, `not_a_repository` | Report as is |
| `origin_missing`, `origin_unreachable`, `remote_head_missing`, `local_head_missing`, `head_stale` | There is no certain default branch. Print `text` and let the user name one |
| `not_human`, `not_shown`, `item_changed`, `stale_version` | As for `reply` |
| `groups_changed` | A coordinator appeared meanwhile. Print `text` with the new choice |
| `unconfirmed` | This request was ordered in an earlier run. Send nothing |

`--continue` needs `--choose` or `--branch` when the request has `text` in `turn`. Without `text` an earlier run broke off before there was a choice: leave both out, and quote what the user says now. The stored requirement does not change.

A `reply` or `request` whose words do not fit into one message that the receiver can read whole is exit 2. Nothing is sent, and the message says what to do. An answer can also be written in the coordinator thread. A new requirement is not stored. For `--continue` the stored request stays open: a shorter answer is enough, or, if the requirement itself is too long, a new `request` with fewer words and `dismiss` for the old one. While the project is still open (`ambiguous`), `--branch` is refused.

`--name` always gives `ambiguous`, also for one match. `--choose` is the 1-based number of an offer. An answer to older offers is refused. An unreadable record is exit 2, never `none`.

### `dismiss`

```text
dismiss --thread THREAD --epoch EPOCH --item LABEL --quotes FILE --own-read FILE
```

Ends any unfinished item or request with the user's own words as proof. `dismissed` has `batch`, `receipt`, `link` and `unconfirmed: true` when an accepted answer may still be applied by the coordinator. For a launch that already led to a coordinator the outcome is `applied`. A dismissed launch can never take its slot later.

## 3. Coordinator commands

Run them in a checkout of the group's repository.

### `route`

```text
route --lead THREAD --group ID
```

Run it before each message to the user and on each re-entry. It never sends.

- `direct` with `reason` (`none`, `retired`, `damaged` or `busy`): speak to the user as always. `damaged` also has `note`, one line to show.
- `evidence_required`: read the Kerrigan thread, then `publish`.

Both have `items`, the unfinished items of this group, and `requests`, its claimed requests. An `open` item has `text`. Write it in this thread when it is not there yet. A `claimed` item has `answer`, `commandPrefix` and `commands` (section 5). Without a registry both lists are empty and nothing is read or written.

### `publish`

```text
publish --lead THREAD --group ID --source-id ID --envelope FILE [--strict] [--update N:R] [--read HUB=FILE]
```

| `outcome` | Meaning |
|---|---|
| `ready` | Stored. `label`, `rev`, and `hostCall` with the doorbell. The same content again gives the same call with `repeated: true`, also when a refresh came between. Make the call unchanged, also with `freshContext: true` (section 2, `turn`) |
| `direct` | Nothing is stored. `reason` as in `route`, or `settled`, `archived`, `deleted`, `unproven`, `session_damaged` |
| `filtered` | Autonomous Mode keeps this item in the coordinator thread |
| `closed` | The item is already finished, or this summary closed the item in `resolves` without a doorbell |
| `exists` | This source ID has other content. `rev` and `text` of the stored version. Use `--update N:R` to change it |
| `stale_version` | `--update` or `resolves` names an old revision |
| `decision_closed` | The named group decision is no longer open |

The order is: the item is finished, the hub is not usable (`direct`), the filter, then the content. A closing `resolves` is applied in each of these cases.

In every case the coordinator ends its turn with the full text in its own thread. After `ready` it adds one line such as "Also in Kerrigan as #12" and uses no blocking choice tool for this question.

### `accept`

```text
accept --lead THREAD --group ID --reply REPLY_ID --own-read FILE
accept --lead THREAD --group ID --local N:R --answer FILE [--option N]
accept --lead THREAD [--group ID] --request REQUEST_ID --own-read FILE
accept --lead THREAD [--group ID] --done LABEL
accept --lead THREAD [--group ID] --failed LABEL --reason TEXT
```

- `--reply` before acting on a reply. `accepted` or `already_accepted` has `label`, `answer` (`quotes`, `option`, `optionText`) and `commandPrefix`. Only then does the reply count as the user's own answer.
- `--local` before acting on something that the user typed in this window and that answers an open item. `--answer` is a text file with exactly these words, at most 20,000 characters, and `--option` the number of the chosen option. Act on `answer` from the result. The same words again give `already_accepted`. Until a command with `commandPrefix` exists, other words replace the stored answer (`accepted`). After that, they give `in_progress` with the stored answer and change nothing: they are a new instruction of the user, and you decide what happens to the commands that exist.
- `--request` before acting on a request. A launched coordinator has no group yet and leaves `--group` out.
- `--done` after the effect is durable: `done`. For a launched coordinator only when this thread leads the slot.
- `--failed` when a request cannot be started: `failed`, with a doorbell as from `publish` when a hub is active. Once a group belongs to the request, only its current lead can end it.

A reply or request that was sent before the hub retired stays valid. One of an older epoch does not.

Every other outcome except `evidence_required` and `in_progress` is a refusal, and the coordinator must not act: `stale_version`, `already_answered`, `already_claimed`, `superseded`, `foreign_sender`, `stale_epoch`, `unknown_item`, `unknown_request`, `message_not_found`, `message_changed`, `wrong_target`, `decision_closed`, `group_closed`, `dismissed`, `not_lead`, `not_claimed`, `not_leading_slot`.

## 4. Envelope

A closed JSON object:

| Field | Rule |
|---|---|
| `version` | `1` |
| `kind` | `milestone`, `blocker`, `decision`, `confirmation`, `interview`, `notice`, `summary` or `resolution` |
| `event` | Only and always for `milestone`: `progress`, `pr-opened`, `pr-merged`, `settled` or `autonomous-ended` |
| `summary` | 1 to 2,000 characters, in the user's language |
| `options` | 2 to 8 different texts of at most 600 characters. Required for `decision` and `confirmation`, optional for `blocker` and `interview`, otherwise refused |
| `recommendation` | At most 600 characters, choice and rationale. Only with `options` |
| `links` | At most 6 texts of at most 1,024 characters |
| `resolves` | `N:R`. Required for `resolution`, optional for `summary`, otherwise refused |
| `decision` | The `decisionId` of this group, only for `decision` and `confirmation` |
| `pendingDecision` | `PD-xxx`, only for `blocker`. The CLI then builds the source ID and `--source-id` is left out |

`blocker`, `decision`, `confirmation` and `interview` stay open until they end. The others are informational. Line breaks and tabs are allowed. Other control characters, unknown fields, and texts with a handoff, inquiry, inquiry reply or Kerrigan marker are errors. Never put a secret or a confirmation code into an envelope.

`--source-id` is a durable ID of the coordinator, such as the `decisionId`, at most 200 characters, and is never used again for another item of the group. Start it with `chat-only:` when the user must act in the coordinator thread itself: an embedded view then shows the link instead of an answer. `--strict` is required for PR merges, destructive Git, releases and data deletion.

Step 2a mockups, model settings, the autonomous audit panel, `request_secret` and the retirement code of `$t3-coordinator-cleanup` stay in the coordinator thread. Publish a `notice` for them.

**Autonomous Mode.** While the session of the group is enabled, only the milestones `pr-opened`, `pr-merged`, `settled` and `autonomous-ended` pass, and a `blocker` whose `pendingDecision` is pending in this session with the category `external-blocker-requires-human`. A `summary` or `resolution` still closes its item without a doorbell. A source ID that starts with `AD-` is always an error.

## 5. Applying an accepted answer

Claimed is not applied. Every `commandId` that carries out the answer starts with `commandPrefix`. `commands` lists what already exists for this claim:

- `{"commandId", "state": "admitted", "status"}`: `group submit` admitted it. Never build it again.
- `{"commandId", "state": "frozen", "command", "payload"}`: `group submit` broke off. `command` and `payload` are the exact stored content. Submit exactly this again.

Compare the list with the answer, submit what is missing, and run `--done` when every action of the answer is admitted. For an answer without a command the effect is the next step of the conversation. After a lead takeover the claim belongs to the new lead. `answer` has the exact words, also when they were typed in the thread of the former lead.

## 6. A launched coordinator

The first message of the thread decides whether Kerrigan launched it. This applies to every entry before the thread leads a group, also after compaction, an interruption or a wake-up. If the Kerrigan folder exists and the first message is no longer in the context, read it first. With a line `T3_KERRIGAN_REQUEST_V1 <requestId>`:

1. `accept --request ID` without `--group`.
2. `t3-flow.py group bootstrap … --kerrigan-request ID` for exactly the named slot, never with `--takeover`.
3. Start the intake, then `accept --done LABEL --group ID`.

If `accept` or `bootstrap` refuses, stop and say so. Never bootstrap without the argument. If the claim is still valid, report the failure with `accept --failed`.

## 7. Messages

| First line | From, to |
|---|---|
| `T3_KERRIGAN_ITEM_V1 <label> e<epoch>` | Coordinator to Kerrigan. Run `turn`. When the message says that it started a new session, run the command in it first, not `start` |
| `T3_KERRIGAN_REPLY_V1 <replyId>` | Kerrigan to a coordinator. Run `accept --reply` |
| `T3_KERRIGAN_REQUEST_V1 <requestId>` | Kerrigan to a coordinator. Run `accept --request`. In a launch it follows `/t3-branch-coordinator` and a blank line |

Each has readable text and short rules for a receiver that does not know Kerrigan. None of them is ever answered automatically.

Messages that start with `Kerrigan #` or `Kerrigan —` are prepared by an embedded view and submitted by the user in the Kerrigan thread. Their exact forms are in [section 9.1 of the bridge contract](native-ui-bridge.md#91-hub). They are the user's words and are quoted whole.
