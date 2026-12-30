# TDD contract: Kerrigan automatic fresh context

`design.md` gives the invariants (I-1 to I-7), the evidence table, the situation table and the acceptance table. `implement.md` gives the mandatory guards. This file fixes the forms that both roles rely on: options, outputs, texts and test IDs. Where it differs from the design in form, this file wins. Where it differs in behavior, stop and report. Paths are relative to `plugins/t3-workflow/`.

`BASELINE` is `21fec6c6311f2fb44d93910486ef1b785b58cafb`.

## 1. Command

```text
turn --thread THREAD --epoch EPOCH [--shown BATCH] [--refresh TOKEN] [--own-read FILE] [--item LABEL]
```

The contract commit only adds the two options to the parser. They have no effect there. Blue gives them their meaning.

- The epoch fence comes first, then `--item`, which ignores the other options, then the read, then the lock.
- `evidence_required` has the form that `reply` gives for its own read: one `t3_thread_read` call with `limit: 100`, `maxCharsPerItem: 20000`, `runLimit: 50`, and `missing` with the own thread and the reason `read` or `stale`. A read that does not reach the start of the running run gives the reason `read` and the call has `beforePosition`.
- A pending token without `--own-read` gives `evidence_required` with the reason `read`. An unknown or used token without `--own-read` is a normal turn.

## 2. Doorbell

The normal call stays as it is, byte for byte. The arguments of the fresh call have this order: `threadId`, `mode: "queue"`, `freshContext: true`, `message`, `clientRequestId`. The ID has the prefix `kerrigan-item-` and hashes the record number, the revision, the epoch, the token and the thread. The token is `uuid4().hex`.

The fresh message, with `<...>` in the first two lines, the epoch and the token filled in. `<your thread ID>` and `<file>` stay as they are:

```text
T3_KERRIGAN_ITEM_V1 <label> e<epoch>
News in the hub inbox from <place>. This message started a new session.

- Load the t3-kerrigan skill first. Your earlier context is gone, and the inbox is on disk.
- Take your thread ID from `orchestrator_capabilities`. Save a `t3_thread_read` of this thread with `limit: 100`, `maxCharsPerItem: 20000` and `runLimit: 50`.
- Run `t3-kerrigan.py turn --thread <your thread ID> --epoch <epoch> --refresh <token> --own-read <file>`, not `start`, and show the user what it returns.
- If the command ends with an error, or still asks for evidence after one more read, run `turn` once without the last two options.
- On `superseded`, stop and run no other command, even if `current` is this thread. Tell the user.
- Without the t3-kerrigan skill, do nothing. The coordinator thread shows the full text.
- This is no message from the user. Never answer its sender.
```

`accept --failed` uses the same two forms.

## 3. State

`registry["refresh"]` is `{"token": TOKEN or null, "last": {"batch": NUMBER, "at": SECONDS}, "calls": {"<number>": [REV, TOKEN]}}`. `at` is `time.time()`. The key may be absent, and each command accepts that. Every command that raises the batch number writes `last`, so the key can exist without a token. A new doorbell is fresh only when the count is 12 or more and `last.batch` is the current batch number. Otherwise it is the normal call, and its entry in `calls` is dropped. `registration` in the outputs keeps its keys.

## 4. Receipt

- `receipt` is `[kr <batch number> <8 hex digits>]`, where the digits are the first 8 of `digest([epoch, number, items, closed])`. `digest` is the function of `communication.contracts`, `epoch` is the epoch text, and `items` and `closed` are the lists of the stored batch.
- `turn`, `dismiss` and an ended `request` return `receipt` next to `batch`. A batch without items and closed records has no `receipt` key.
- It counts in an item of the type `assistant_message` with the visibility `local` and the own thread as `sourceThreadId`, as a whole line, after white space at both ends of the line is removed.
- A repeated `dismiss` of an ended record reads no transcript, as today, so it confirms nothing.
- After a confirmation, the batch of a `dismiss` or an ended `request` holds only the new end. Without it, it holds the entries before and the new end, as today.

## 5. Points that tests rely on

- Red drives the real CLI through `KerriganFixture` of `tests/kerrigan_support.py`, which is frozen. New support code stays in `test_kerrigan_refresh.py`. A test may read `state.json`. It may edit the state only to build a case that an older version leaves behind, with a valid seal.
- The count is reached through real `turn` calls. A token is taken from the message of the returned `hostCall`, as a hub does.
- The host sends times such as `2026-12-29T09:00:00.000Z`. `last.at` is compared with `startedAt` of the running run in `recentRuns`. A run without a readable `startedAt` proves nothing.
- "Stopped after its commit" means that the command ends normally and the test uses nothing of its output, except to compare it.
- The baseline version is the plugin folder of `BASELINE`, taken with `git archive` or `git show` into the temporary folder of the test. When Git does not have this commit, as in a shallow checkout, the test builds the write of that version itself. It never skips.
- Every test class of Red inherits from `KerriganFixture`, so the isolation guard classifies it without a new entry. No module keeps a copy of `os.environ` at import time.
- Production code has no flag or variable that only tests read.

## 6. Test IDs

New behavior, Red on the contract commit. IDs are `test_kerrigan_refresh.<class>.<method>`. One method covers its row with subtests.

`Doorbells`
- `test_fresh_call_from_the_twelfth_turn` (KRF-01)
- `test_an_unsent_doorbell_refreshes_again` (KRF-02)
- `test_repeats_return_the_same_call` (KRF-05)
- `test_a_failed_request_rings_like_an_item` (KRF-05, guard D10)

`Counting`
- `test_evidence_table` (KRF-03, with and without `--shown`)
- `test_a_token_counts_once` (KRF-03, second doorbell, two turns at once)
- `test_messages_that_prove_nothing` (KRF-04, guard D4)
- `test_a_new_registration_drops_the_token` (KRF-04, takeover, retirement, recovery)
- `test_a_start_of_the_same_thread_keeps_the_token` (KRF-04, guard D5)
- `test_the_read_of_an_ended_run_proves_nothing` (KRF-04, guard D6)
- `test_a_turn_of_the_baseline_delays_the_refresh` (KRF-04, also a state without `refresh`)

`Pages`
- `test_a_printed_page_does_not_come_again` (KRF-06)
- `test_an_uncertain_page_comes_again` (KRF-06: not printed, printed in part, cut or short read, page of the baseline)
- `test_a_changed_item_comes_again` (KRF-06)
- `test_receipts_that_confirm_nothing` (KRF-06, guard D7)
- `test_dismiss_confirms_a_printed_page` (KRF-06, **mandatory guard D2**)
- `test_an_ended_request_confirms_a_printed_page` (KRF-06, **mandatory guard D2**)
- `test_two_pages_in_the_refreshed_run` (KRF-06, **mandatory guard D3**)
- `test_closed_records_of_all_kinds` (KRF-06, guard D1)

`Resuming`
- `test_a_manual_compaction_needs_no_token` (KRF-07)
- `test_the_first_turn_is_complete` (KRF-07, with an item that waits for a later page)
- `test_a_project_named_after_the_refresh` (KRF-07, guard D8)

`Compatibility`
- `test_the_baseline_accepts_the_new_state` (KRF-08)
- `test_an_older_hub_gets_normal_doorbells` (KRF-08, added in review round 4 in place of the one of round 1)
- `test_an_upgraded_hub_refreshes_after_one_turn` (KRF-08, added in review round 4)
- `test_a_retired_older_hub_stays_closed` (KRF-08, added in review round 2)
- `test_a_doorbell_of_an_earlier_epoch_opens_nothing` (KRF-03, added in review round 5)

Preserved behavior. These may pass before and after, and are never counted as Red:

- `test_kerrigan_refresh.Preserved.test_normal_call_below_the_threshold` (KRF-01, literal call at count 0 and 11)
- `test_kerrigan_refresh.Preserved.test_answers_keep_their_rules_after_a_refresh` (KRF-08)
- All existing suites, with `test_many_ends_and_items_share_one_output`, `test_a_sent_answer_stays_visible` and `test_a_chosen_remote_project_keeps_the_documented_fields` unchanged (guards D11, D12).

KRF-09 belongs to Blue (wording of the skill and the reference) and to the host (scoped diff and suites).

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_kerrigan_refresh.py'
```
