# Execution plan: Kerrigan automatic fresh context

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-7, the evidence table, the situation table, KRF-01 to KRF-09). Paths are relative to `plugins/t3-workflow/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes these sections through `--scope-brief`. Allowed files: `kerrigan/*.py`, `scripts/t3-kerrigan.py`, `skills/t3-kerrigan/SKILL.md`, `references/kerrigan.md`, `tests/test_kerrigan*.py`, and the classification of a new test file in `tests/test_observation_isolation.py`. No edit in `communication/`, `policy/`, `nativebridge/`, `retirement/`, the installer or the Autonomous Mode scripts. No new `kerrigan/*.py` module, because the installer lists the modules by name.

Accepted limits, not to be reopened: the transcript cannot show whether a doorbell was sent with `freshContext` (D4), and a page that was printed only in part, or by an older version without confirmation, comes again as a whole.

## Stop conditions

Stop and report `blocked-replan-required` through the result channel if:

- a file outside the allowed list must change, or a Native Bridge suite fails because of the change;
- a guard below cannot be made green as the design describes. Do not weaken the test;
- a real host answer differs from the design: a queued fresh message does not start its own run, is not the first `user_message` of it, or the earlier messages are not readable.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/test_kerrigan_refresh.py` (new, with its own support code) | Business tests through the real CLI with `KerriganFixture`, before the implementation is visible |
| Blue | `kerrigan/{registry,wire,inbox,replies,requests}.py`, `scripts/t3-kerrigan.py`, `skills/t3-kerrigan/SKILL.md`, `references/kerrigan.md`, `tests/test_kerrigan_unit.py`, `tests/test_kerrigan_delivery.py`, `tests/test_kerrigan.py`, the classification in `tests/test_observation_isolation.py` | Implementation, unit tests, documents |

The lists do not overlap. `tests/kerrigan_support.py` is outside the allowed pattern and stays unchanged. Each production file stays below 500 lines. `inbox.py` starts at 457, so evidence code goes to `replies.py` and token code to `registry.py`. An existing test changes only when it pins the exact keys of a result that now has `receipt`, or `start` as the only reset. `test_many_ends_and_items_share_one_output`, `test_a_sent_answer_stays_visible` and `test_a_chosen_remote_project_keeps_the_documented_fields` pass unchanged.

## Steps

1. **Freeze the contract.** Fix options, outcomes, the text of the fresh doorbell, the form of the receipt, and the test IDs. Record the baseline of the affected suites. Red writes `test_kerrigan_refresh.py`. Behavior that stays is recorded as a regression guard, never as Red.
2. **Texts.** In `wire.py`: both forms of `doorbell` and the receipt line. The normal doorbell and every block of an entry stay byte for byte.
3. **Token.** In `registry.py`: `REFRESH_TURNS`, the `refresh` data and the one function that decides the token of a doorbell. Use it in `Publication.store` and `requests._finish`.
4. **Turn.** `--refresh` and `--own-read` in the CLI. In `replies.py` the evidence for `turn`: usable read, start of the run, proof of the token, receipt lines of earlier runs. In `inbox.turn`: the count rule, `last`, the page rule before `_refresh`, and the `open` line of an item on a later page.
5. **Receipt at every exit with a batch.** `turn`, `dismiss`, and an ended `request` through `Case.run`. `inbox.tell` also writes `last`.
6. **Skill and reference.** Remove the request to compact. Add the section for a refreshed session: first command, the single fallback, a new read in each run, the receipt line after each page, `superseded` by the same thread, short answers, conversation without a label, the open request choice. Update sections 1, 2, 3 and 7 of the reference.
7. **Verify** on the final commit, as listed below.

Steps 2 and 3 come first. Ship steps 2 to 6 in one change.

## Test and acceptance mapping

The proofs of each row are in the acceptance table of `design.md`. They are part of this plan.

| Acceptance | Test ID | Red business proof | Blue proof |
| --- | --- | --- | --- |
| AC-1, AC-2 / CE-1 | KRF-01 | `publish` at counts 0, 11, 12 and 13 | Literal call of both forms |
| AC-3 / CE-2 | KRF-02 | A fresh call that nobody sends | Token function |
| AC-4 / CE-2 | KRF-03, KRF-04 | Evidence table and proofs through `turn`, two processes at once | Proof predicate |
| AC-5 / CE-2 | KRF-06 | Situation table through `turn`, `dismiss` and `request` | Receipt form and its search in the transcript |
| AC-6, AC-10 / CE-1, CE-2 | KRF-07 | Manual compaction, later page, project named after the refresh | `open` line |
| AC-7 / CE-3 | KRF-05 | Repeats across threshold, reset, `start`, new lead and new holder | `calls` entries and their removal |
| AC-8, AC-9 / CE-3 | KRF-08 | Old state file, new state in the baseline version, answers after a refresh | Existing quote, strict, epoch and `unconfirmed` tests |
| AC-11, AC-12 / CE-4, CE-5 | KRF-09 | | Wording of skill and reference, scoped diff, suites below |
| CE-6 | | Red-to-Green record for each ID | Calibration, Stage 3 review and PR evidence |

Affected behavior that is kept: `start`, `route`, `reply`, `request`, `accept`, `dismiss` and `retire` outcomes, the sealed state file, the normal doorbell, `--shown`, paging, pruning, and the Native Bridge projection.

## Mandatory guards from the design review

The design review was closed by a user decision after five rounds (`dispose_and_close_review`). **The guards of D2 and D3 are conditions for Stage 2.** No reviewer has seen the last edit of these two classes, so the Red author writes both tests from `design.md` before the implementation is visible. The ledger lists no further implementation checks.

- [ ] D2, I-4, `tests/test_kerrigan_refresh.py`: KRF-06 dismiss and ended request after a printed page, stopped after their commit. Through the real CLI: `turn` returns a page, the hub prints it with its receipt, and `dismiss` (then the same with a `request` that ends as `not_registered`) commits. Nothing of its result is printed. A refreshed `turn --own-read` returns the new end and no entry of the page. When the read of the command does not hold the receipt, the page comes again with the new end
- [ ] D3, I-4, `tests/test_kerrigan_refresh.py`: KRF-06 two pages in the refreshed run with a used and with a pending token, KRF-03 with and without --shown. Through the real CLI: the first call returns a page with `more: true`, the second repeats all options and adds `--shown` with this batch. The first page does not come again, the next page comes, every entry comes once, and a token that was not proven stays pending
- [ ] D1, I-4, `tests/test_kerrigan_refresh.py`: KRF-06 closed records of all kinds, with long quotes and details
- [ ] D4, I-2, `tests/test_kerrigan_refresh.py`: KRF-04 messages that prove nothing
- [ ] D5, I-2, `tests/test_kerrigan_refresh.py`: KRF-04 same-thread start of both versions before the doorbell runs
- [ ] D6, I-2, `tests/test_kerrigan_refresh.py`: KRF-04 ended fresh run with a counted turn, a late save, and a baseline start with 12 turns
- [ ] D7, I-4, `tests/test_kerrigan_refresh.py`: KRF-06 receipt in other messages, in a longer line and of an older batch
- [ ] D8, I-6, `tests/test_kerrigan_refresh.py`: KRF-07 requirement whose project is named after the refresh
- [ ] D10, I-3, `tests/test_kerrigan_refresh.py`: KRF-05 failure first without an active hub, then with one, and after a new holder
- [ ] D11, I-5, `tests/test_kerrigan_delivery.py`: test_a_sent_answer_stays_visible unchanged
- [ ] D12, I-5, `tests/test_kerrigan_replies.py` and `tests/test_kerrigan_requests.py`: KRF-08 existing reply and request suites unchanged

Advisory, in the skill text: an open request choice is printed once after a refresh (D9), and `superseded` that names this same thread ends the handling of the message, without `start` (D13, changed in review round 5).

The baseline version for KRF-04 and KRF-08 is the code of `21fec6c`. Take it with `git show` into the temporary folder of the test, or build its writes in the test when Git history is not available, as in a shallow checkout. Say in the test which one it uses.

## Verification

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_kerrigan*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py test_kerrigan
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
```

Also install into a temporary `--target`, run `--check` there, then `--uninstall`. Show that `git diff --name-only 21fec6c` lists only allowed files and this task folder. Run the live check of the design in an authorized isolated hub, or report it as open.
