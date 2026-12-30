# Kerrigan automatic fresh context

When a new publication finds the hub at 12 turns or more, its Coordinator gets one queued doorbell with `freshContext: true`. The fresh hub session loads the skill, proves with a token that this doorbell started its run, and continues from disk in the same thread. The PRD holds the locked decisions, non-goals and assumptions. No further product decision is needed.

## Invariants

- **I-1.** One state file, one active holder, one count. A refresh keeps the thread, its visible messages, the epoch and all stored work.
- **I-2.** `publish` and `accept` never change `turns`. While the count is due and `last` has the current batch number, every new doorbell is fresh and carries the one pending token. The first `turn` that proves the token uses it up and sets the count to 1. When the proof is not certain, the turn counts as usual and the token stays pending.
- **I-3.** Within one registration, a repeat of a `publish` or `accept --failed` that returned a call returns the same call byte for byte and writes nothing.
- **I-4.** Outside `reply`, only two things confirm a page: `--shown` with the current batch in `turn`, as today, or the receipt of the current batch in the own transcript. Both confirm the whole page through `_confirm`. No text of an entry is compared.
- **I-5.** The block of an item, the entries in `closed`, and every check of an answer stay as they are. A successful `reply` still marks its item `listed` after its own showing check.
- **I-6.** Receipt and token authorize nothing. The quote, prior-showing, strict, epoch and `unconfirmed` checks stay as they are.
- **I-7.** The state keeps `version` 1, the exact top-level and row keys, and `batch` as `number`, `items`, `closed`. The only new data is one optional key inside `registry`. Host reads and group surveys stay outside the state lock.

## Doorbell and replay

`registry` may hold `refresh`:

```json
{"token": "<random nonce, or null>", "last": {"batch": <number>, "at": <time>},
 "calls": {"<record number>": [<revision>, "<token>"]}}
```

`token` is the pending refresh. `calls` names the doorbells that were built fresh, so that a repeat can build them again. `last` is the newest known batch number and the time of its change. The batch number only rises: every counted `turn` of every version raises it, `dismiss` and an ended `request` too, and `start` does not touch it. The code that raises it also writes `last`. So `last` has the current number exactly when a version with refresh support counted the latest turn. When it is missing or has another number, an older version was at work. A missing `refresh` key means none of the three.

`registry.py` owns this data and the constant `REFRESH_TURNS`. One function there takes the state, the record number, the revision and whether the doorbell is new. It returns the token for the call, or none.

- **New doorbell, count below 12.** No token. The entry of an older revision of this record is dropped. The call is the one of today, byte for byte, without `freshContext`.
- **New doorbell, count at 12 or more, but `last` is missing or has another number.** As below 12: no token and the normal call. An older version could not confirm a refresh, so each new doorbell would clear its context again. The first counted turn of a version with refresh support writes `last`, and the next new doorbell is fresh. The user approved this exception to the literal Locked Decision 1 in review round 4 (Kerrigan #63). It replaces a message text that sent an older hub to `start`, which no epoch check protects.
- **New doorbell, count at 12 or more, and `last` has the current number.** It takes the pending token or creates one, and writes `calls[number] = [revision, token]` in the transaction that stores the publication. Entries whose record no longer exists are dropped here.
- **Repeat.** It only looks up `calls`. An entry with this revision gives its token, also after the token was used up. Otherwise the call is the normal one, whatever the count is now.

`wire.doorbell` builds both forms. The fresh form is a pure function of the arguments of today and the token. It has `freshContext: true` after `mode`, a `clientRequestId` that also hashes the token, and the first line `T3_KERRIGAN_ITEM_V1 <label> e<epoch>`.

`Publication.store` treats a stored content digest as a repeat, as today. In `requests._finish`, a doorbell of `accept --failed` is new when this command moved the request from `CLAIMED`. When the hub is not active at the first failure, there is no doorbell and no entry. A later repeat with an active hub gives its normal doorbell, as today, whatever the count is, because no earlier call exists that it could repeat. After a new holder a repeat gives the normal call with the new epoch, also as today. All checks of the caller stay before the shared function.

The fresh message tells the receiver, in this order:

1. Load the `t3-kerrigan` skill. The earlier context is gone, and the inbox is on disk.
2. Take the thread ID from `orchestrator_capabilities`, and save a `t3_thread_read` of this thread with the limits of `--own-read`.
3. Run `turn --thread <own ID> --epoch <epoch> --refresh <token> --own-read <file>`, not `start`, and show the user the result. The epoch and token are filled in.
4. If the command ends with an error, or still asks for evidence after one more read, run `turn` once without the last two options.
5. On `superseded`, stop and run no other command, even if `current` is this thread, and tell the user.
6. The two last rules of the normal doorbell: do nothing without the skill, and never answer the sender.

If a Coordinator stops before the send, the count stays due and the next new doorbell is fresh too. Several fresh doorbells can wait in the queue. Each clears the context, one resets the count, and each finds the receipts.

## The refreshed turn

`turn` gets the options `--refresh TOKEN` and `--own-read FILE`. `replies.py` prepares the existing `Transcript` outside the lock and passes it to `inbox.turn`. The epoch fence comes first. `turn --item` stays a read-only lookup and ignores the other options. Two rules work independently:

- **Count.** A proven pending token sets the count to 1. In every other case the turn counts as today.
- **Page.** `--shown` works as today, also together with `--own-read`. A usable own read also confirms the current batch when it holds its receipt. Neither depends on the token. The command in the doorbell has no `--shown`, because a session that lost its memory cannot know what it printed.

| Evidence | Outcome |
|---|---|
| Pending token without a read, or with a read that does not reach the start of the running run | `evidence_required`. Nothing is written |
| Unknown or used token | The token is ignored. It needs no read |
| `--own-read` missing on disk or stale | `evidence_required`, as in every command with this option. Nothing is written |
| `--own-read` malformed or without a running run | Exit 2 as today. Nothing is written |
| Usable read, pending token not proven | Counts one turn. The token stays pending. The page rule applies |

The CLI keeps no count of attempts. The message and the skill set the bound: one more read, then one plain `turn`. That turn resets nothing and can return a page again.

**What proves the token.** All of these hold:

- The token equals the pending one.
- The first `user_message` of the running run in the read is local to this thread, not cut, `createdBy: agent` and `creationSource: mcp`. Its first line is a doorbell line with the current epoch, and it contains the token.
- `last` has the current batch number, and the running run has a `startedAt` in the read that is later than `last.at`. So no turn was counted since this run started.

**Limits.** The CLI knows the running run only from the saved read. The skill makes a new read in each run. If a later run still passes the read of an ended one, the third condition refuses it as soon as any turn was counted, by any version. Without such a turn nothing was counted since the clearing, so 1 is the right count. When an older version counted between the doorbell and its run, the proof fails although the run is fresh. The next new doorbell then refreshes again. The transcript has no field that shows whether a message was sent with `freshContext`. This was checked on a real thread of this machine that was refreshed 11 times. Locked Decision 2 names a token in the doorbell as sufficient proof. The CLI returns `freshContext`, token and message in one `hostCall`, which every caller makes once and unchanged. In each of these cases the worst effect is a refresh that comes later or once more. No entry depends on the count.

**Lifetimes.** A new holder gets a new `registry`, so takeover, replacement, retirement with a new start, and recovery drop the token, and the fence refuses the old epoch. A same-thread `start` of any version keeps it and leaves the batch number alone. A doorbell that waited during that `start` still clears the context, and its turn then sets the count to 1.

The transaction checks the fence, the token and `last` again, uses up the token, counts, confirms the page, then runs the existing `_refresh`, paging and output. The result of a proven turn has `turns: 1` and `refreshDue: false`.

## Recovering what the user saw

Today `--shown N` is the statement of the hub that it printed page N. A refresh loses this statement with the memory. So the hub now also writes it where a refresh cannot remove it: into the visible thread.

- Every result that returns a batch with content also returns `receipt`, one short line: `[kr <batch number> <8 hex digits>]`. The digits are a hash of epoch, number, `items` and `closed` of the batch. This covers `turn`, `dismiss` and a `request` that ends at once. For the last one `Case.run` adds it, and the result of `Case._project` stays as it is.
- The hub prints the entries of the page and then the receipt as a line of its own. It prints it only under the condition that holds for `--shown` today: all entries of this page are printed. After a `dismiss` or an ended `request` the receipt stands for all that the new batch holds, like its `batch`.
- A turn with a usable own read computes the receipt of the current batch from the locked state. When a local assistant message of this thread has it as a line of its own, the turn runs `_confirm` for this batch, before `_refresh`. The message can be of an earlier run or of the running one. Human and agent messages and tool results prove nothing.
- `dismiss` and `request` have an own read already. When they give the batch a new number, `inbox.tell` first applies the same rule. If the page is confirmed, the new batch holds only the new end. Otherwise it also keeps the entries of the page, as today. This needs no new option. The skill prints a page and its receipt before it runs another command.

The receipt comes after the page, so an answer that breaks off has none. It names one batch, and only the current one counts, so an older receipt confirms nothing. A text inside the page cannot hold its receipt, because the page is fixed before its number exists. No entry text is compared, so quotes, copies, changed links, long texts and split messages need no rule.

| Situation | Outcome |
|---|---|
| Page and receipt printed | Confirmed. It does not come again |
| Page returned and not printed, or printed in part | No receipt. The page comes again |
| First page printed, `--shown` given, second page not printed | Only the second page comes |
| Item changed, or a record ended after the page | `_confirm` marks the revision and the ends that the batch names. The new content comes |
| Page and receipt printed, then `dismiss` or an ended `request` broke off before its result was printed | The command has confirmed the page. Only the new end comes |
| The same, but the read of the command does not hold the receipt, or a repeated `dismiss` has no read | The page comes again with the new end |
| Read cut, or it does not reach the receipt | The page comes again |
| Page of an older version, not confirmed | It comes once more, with a receipt |
| Turn committed and the run ended before printing | The new batch has no receipt. It comes again |
| Block shown by `turn --item` or a refusal | This was never a confirmation. As today |

The unit is the page, as in `--shown`. A page of which only a part was printed comes again as a whole, because it is not certain what the user saw. `_refresh` never reads a transcript, so the Native Bridge projection cannot confirm anything.

## What the hub and the user see

- `refreshDue` stays in the output and only says that the next new doorbell will refresh. The skill no longer asks the user to compact.
- After a manual `/compact` or `/clear` the skill keeps its rule to run `start` again, which sets the count back, and then runs `turn` with `--own-read`. If the hub only gets a doorbell, that turn counts as usual and the next due doorbell refreshes.
- `open` in `turn` also has the line of an open item whose block waits for a later page, so the first turn after a refresh names every open item. A further page needs only `turn --shown`.
- `superseded` with this same thread as `current` means that the doorbell is older than the registration. Then the hub stops and tells the user that they can ask to continue Kerrigan. No message leads to `start`, because `start` checks no epoch and could open a hub again that the user has closed in the meantime. The inbox stays, and the next new doorbell has the current epoch. This replaces the first answer to D13 (review round 5).
- **Short answers.** Before mapping an answer without a label, the hub loads every candidate with `turn --item` and reads the last showing in the own read. It acts only when target and meaning are certain, otherwise it asks.
- **Conversation without a label.** A refresh can come between a hub question and its answer, for example which project a new requirement is for. After a refresh the hub reads the latest human messages and its own output after them in the saved read. If its last question has no label, it continues there and quotes both the earlier requirement and the new reply, which `Statement` accepts today. If the meaning is unclear, it asks and names the earlier message. It never takes such a reply as the answer to an open item because only one is open.
- The user sees the receipt as one short line at the end of a page. The skill says nothing more about it.
- An open request choice is printed as `text` once after a refresh.
- A refresh sends nothing again. Unfinished replies and requests keep their `unconfirmed` rules.

## Scope, compatibility and rollback

Changes stay in `kerrigan/registry.py`, `inbox.py`, `replies.py`, `requests.py`, `wire.py`, the CLI, the skill, the reference and the Kerrigan tests. The installer lists the modules by name, so there is no new module. The Native Bridge calls `inbox.survey` and `inbox._refresh`, and their signatures stay.

An older version accepts the new state, because it does not check inner keys of `registry`. It builds normal doorbells, also for a repeat of a fresh one. That can cause one more doorbell while two versions run, and loses nothing. A hub of an older version gets normal doorbells only and keeps its present behavior. When the version goes back between a fresh doorbell and its run, the older CLI refuses the new options with exit 2, and step 4 of the message leads to a plain `turn`, which checks the epoch. It changes the batch number without `last`, so the next new doorbell is normal. No message sends a hub to `start`, because `start` could open a hub again that the user had closed. A rollback reverts code and documents and leaves the state as it is.

## Acceptance and evidence

Record a failing test before each new behavior. Mark checks of present behavior as regression guards. Use the CLI fixture for entry points and the in-process fixture for races.

| Test | Criteria | Proof |
|---|---|---|
| KRF-01 | AC-1, AC-2 | Literal normal call at count 0 and 11. Fresh call at 12 and 13: queue, hub thread, first line, filled epoch and token, instructions |
| KRF-02 | AC-3 | A fresh call is never sent. The count is unchanged and the next publication is fresh with the same token |
| KRF-03 | AC-4 | Every row of the evidence table with pending, used and unknown tokens, each with and without a current `--shown`. Identical state bytes after `evidence_required` and exit 2. Count 1 once, a second doorbell of the same token, two turns at once |
| KRF-04 | AC-4, AC-9 | No reset for a human message, one that is not local or not from an agent, a cut one or one later in the run, a wrong epoch or token, and after takeover, retirement and recovery. A same-thread `start` before the doorbell runs, also of the baseline version. The read of an ended fresh run after a counted turn, a late save, and a baseline `start` with 12 baseline turns. A fresh run after a baseline turn keeps the token. A state without `refresh` |
| KRF-05 | AC-7 | Repeats across the threshold, the reset, `start` and a new lead: same bytes, nothing written. `accept --failed` new and repeated, for a launch without a group, first without an active hub and then with one, and after a new holder |
| KRF-06 | AC-5 | Every row of the situation table. A receipt in a human message, a tool result, inside a longer line, and of an older batch, and one in the running run. `dismiss` and an ended `request` after a printed page, stopped after their commit. Two pages in the refreshed run, where the second call repeats all options and adds `--shown`, with a used token and with one that stays pending. Closed records of all kinds |
| KRF-07 | AC-6, AC-10 | Manual compaction, complete open, reply and request facts, a waiting later page, and a requirement whose project is named after the refresh |
| KRF-08 | AC-8, AC-9 | New state in the baseline `store._check`. Existing strict, quote, revision, epoch and `unconfirmed` suites, with `test_a_sent_answer_stays_visible` unchanged |
| KRF-09 | AC-11, AC-12 | Scoped diff, wording of skill and reference, and the suites of CE-5. `test_many_ends_and_items_share_one_output` and `test_a_chosen_remote_project_keeps_the_documented_fields` pass unchanged |

Ship the doorbell, the token and the receipt together. The Dispatcher thread of this repository already shows the host behavior that the design needs: a queued fresh message starts its own run, is the first message in it, a new provider session answers it, and the earlier messages stay readable. Before delivery, repeat this in an authorized isolated hub with several queued fresh messages. The fixtures do not prove host behavior. If no such hub is available, report this check as open.
