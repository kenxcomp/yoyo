# Execution plan: Kerrigan, the machine-wide coordinator hub

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-15, acceptance map in section 15). Paths are relative to `plugins/t3-workflow/` unless they start with `docs/`, `README`, `CLAUDE.md` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions. Stage 3 passes those three sections through `--scope-brief`. Anything outside them is a separate task.

The user closed the design review after round 5 (`dispose_and_close_review`). The three last fixes (D1, D2 and D12) had no further independent review. Their guards below are therefore mandatory and must run against the real commands.

## Stop conditions

- The new production files pass 1,150 lines together: stop and report a scope question. Never cut an end state or a proof.
- A live host check contradicts the design: stop and report it with `decision.required`. Do not add another rule on your own.
- An existing suite needs a weaker assertion: stop and report.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/kerrigan_support.py`, `tests/test_kerrigan.py`, `tests/test_kerrigan_replies.py`, `tests/test_kerrigan_requests.py`, `tests/test_routing_diagrams.py` | Business tests through `scripts/t3-kerrigan.py` and `scripts/t3-flow.py`, with real Git repositories and real processes |
| Blue | `scripts/t3-kerrigan.py`, `kerrigan/`, the `crossrepo/` and `communication/` files of design section 2, `scripts/install-skills.sh`, `tests/test_kerrigan_unit.py`, `tests/test_kerrigan_delivery.py`, `tests/test_install.py`, `skills/`, `references/`, `.codex-plugin/plugin.json`, READMEs, `CLAUDE.md`, `docs/agent-architecture.md`, `docs/images/`, the routing and business-flow SVGs | Implementation, unit tests, documents |

The lists do not overlap. Blue changes `tests/test_install.py` only to add the new skill and runtime files. All other existing tests stay frozen. Red uses only the command line, the message shapes and the outcomes that step 1 freezes. A pause or kill inside a command uses a patch in a child process. No production flag is added for tests.

## Steps

### Phase A: contract and preparation

1. Write `references/kerrigan.md`: commands, outcomes, states, envelope, markers and limits. Freeze the test IDs of the table below in the TDD contract.
2. Run live checks 1, 2 and 4 of design section 17 in a scratch thread and save the reads as fixtures without private data. The queued-message rule and the launch arguments depend on them.
3. Red writes the tests and records the baseline. New behavior is Red because the CLI does not exist. Existing suites are recorded as preserved, never as Red.
4. Blue: prepare `crossrepo/` (no-source mode, extracted probe, slot check and launch call, reader of the grouped session file). Gate: all `test_cross_repo*` and `test_peer_inquiry*` suites pass unchanged.

### Phase B: hub

5. Blue: `kerrigan/store.py` and `kerrigan/registry.py`, the role check in both record transactions, and the early check in `bootstrap`. Gate: AC1, AC3 and the guards of D5 and D7. Run every existing group, flow and retirement suite, because all their writes now pass the check.
6. Blue: `wire.py` and `inbox.py`. Gate: AC2, AC4, AC5, AC10, AC11 and the guard of D10.
7. Blue: `replies.py`, with the slot lock in `accept` and the facts in `route`. Gate: AC6, AC7, AC8 and the checks and guards of D1, D2 and D11.
8. Build the send and launch path of `requests.py` and `accept --request`, then run the live check D19 before the rest of the module is finished.
9. Blue: finish `requests.py`, `dismiss` for launches and `--kerrigan-request` in `bootstrap`. Gate: AC9, AC12 and the check and guard of D12.
10. Merge Red first, confirm Red, merge Blue, confirm Green for each ID. Run the race and kill tests 20 times in a row on macOS.

### Phase C: skills, documents and proof

11. Skills: `t3-kerrigan`, the short section in `t3-branch-coordinator` with the first-message rule before bootstrap, the filter rule in `t3-autonomous-mode`, one line in `t3-branch-dispatcher`, one exception in `references/requirement-interview.md`.
12. Installer, `tests/test_install.py`, plugin metadata, version and skill counts (design section 13). Remove each new runtime file once and confirm that `--check` fails.
13. READMEs in both languages, `docs/agent-architecture.md`, `CLAUDE.md`, four routing SVGs, and the two business-flow SVGs through their generator only. Render all six and inspect them.
14. Run the verification below on the final commit.

## Test and acceptance mapping

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1, AC3 | `test_kerrigan.py`: state table, two starts at once, every hub command from an old thread | Registry decision table |
| AC2, AC4, AC5 | `test_kerrigan.py`: one test per direct reason, envelope refusals, repeat, update, late publication, parallel `publish` | Closed shapes, limits, digest |
| AC6, AC7, AC8 | `test_kerrigan_replies.py`: exact target, refusals, lead takeover, closed group, kill after each write | Matcher with split and one-line showings |
| AC9 | `test_kerrigan_requests.py`: 0, 1 and many from another repository, the same repository and outside Git | No-source mode, slot check |
| AC10, AC11 | `test_kerrigan.py`: filter matrix, two sessions with the same `PD-001`, damaged session files, closing summary | Filter table |
| AC12 | Existing cross-repo and inquiry suites with an active registry | - |
| AC13 | `test_routing_diagrams.py` | `test_install.py`, rendered SVGs inspected by eye |
| AC14 | Every suite in `CLAUDE.md` | - |

The further required cases of design section 15 belong to the file of their command. Affected retained behavior: every command that writes a group or flow record, `group bootstrap` and takeover, cross-repo discovery and launch, peer inquiry, autonomous sessions, sidebar tidy and coordinator retirement.

## Codified invariants and guards

| Class | Invariant | Guard test |
| --- | --- | --- |
| D1 | I-2 (also I-4) | kill start --recover after the copy, run ordinary start in the same thread, then reissue an identical item and branch offer |
| D2 | I-3 (also I-15) | both accept forms paused before the write against real settle-cleanup and command completion |
| D5 | I-1 | start from another folder with an archived own project that records a live role; clean repository racing its first bootstrap |
| D7 | I-1 | role fields taken from sidebar/records.py, each written through its real command against start; bootstrap after each unsuccessful or killed start |
| D10 | I-2 | replay of a pruned milestone and a pruned decision |
| D11 | I-3 | real group submit interrupted between file and record, and between two commands of one claim, then recovery by a new lead |
| D12 | I-9 | dismissed claim, recovered hub, receiver resumed with fresh context through the normal entry; ordinary coordinator bootstraps without a registry |

No `REVIEW.md` rule is needed.

## Implementation checks from the design review

These rows are copied from the ledger. Tick a row only after its scenario ran with the expected outcome.

- [x] D1 [BLOCKER] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-kerrigan.py reply and request --continue (plus live T3 host queued-message probe)","expected":"Case (1) and (4) return not_shown; (2) succeeds; (3) accepts rev 1 for ordinary items, returns confirm_here for strict items, and returns item_changed for rev 2; the live host message triggers human_failure == 'confirmation_queued'.","invariant":"I-2 and I-4: an answer or choice is accepted only when an earlier assistant run in the same thread displayed the complete current label, summary, and options/choices after the current allocation, and a queued message is accepted only for rev 1 when its quote names #N.","scenario":"Run (1) crash after turn before assistant output, (2) split assistant messages with multi-line summary/options, (3) queued reply '#5 A' against rev 1 vs rev 2, and (4) start --recover followed by an identical question/branch offer in the same thread; separately send a message while a live T3 hub turn is running."}
- [x] D11 [BLOCKER] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-kerrigan.py accept/route combined with python3 -B plugins/t3-workflow/scripts/t3-flow.py group submit and group bootstrap --takeover","expected":"route reports the orphaned immutable command file path to the new lead; resubmitting that exact file passes publish_immutable_json digest verification and admits the command once; once admitted in any status (including completed or rejected), route reports admitted and accept --done closes the item.","invariant":"I-3: an accepted reply is applied at most once and survives a crash between publish_immutable_json and group record commit as well as lead takeover, without digest conflict or duplicate admission.","scenario":"Accept a reply, interrupt group submit immediately after publish_immutable_json creates commands/<groupId>-<cmdId>.json and before group_transaction writes commands[cmdId], perform group bootstrap --takeover to a new lead, call route, resubmit the returned frozen command file, and run accept --done; repeat with an already-completed and an already-rejected command row."}
- [x] D11 [BLOCKER] {"entrypoint":"t3-kerrigan.py accept --reply, route and accept --done, together with t3-flow.py group submit and group bootstrap --takeover.","expected":"Route reports the first admission without completing the claim. The second action is admitted once, using the exact frozen file when it exists. Completion follows only after both rows exist.","invariant":"A claim survives lead takeover. Each required action is admitted once, and the claim remains open until every required action has an admission row.","scenario":"Accept an answer requiring two commands. In one run, interrupt after admitting the first command. In another, interrupt after publishing the second immutable envelope and before its group row is written. Take over the group with a new lead in both cases."}
- [x] D12 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-kerrigan.py dismiss and python3 -B plugins/t3-workflow/scripts/t3-flow.py group bootstrap","expected":"In (a), dismiss closes the request as dismissed, T1's subsequent bootstrap from the worktree is refused, and T2 bootstraps the slot cleanly; in (b), dismiss waits on groups.lock, observes T1 leading the slot, clears revocation, and closes the request as applied.","invariant":"I-9: one repository slot has at most one unfinished launch, and a dismissed claimed launch can never later bootstrap the slot (even after waking from settled), whereas a claimant that already won bootstrap before dismiss closes as applied.","scenario":"Launch coordinator T1 for (repo R, main), have T1 claim the request, then run (a) dismiss before T1 invokes bootstrap from a linked worktree of R followed by a replacement launch T2, and (b) T1 paused inside groups.lock during bootstrap while dismiss runs."}
- [x] D19 [SHOULD_FIX] {"entrypoint":"Kerrigan request, live t3_thread_launch and t3_thread_read, then accept --request and t3-flow.py group bootstrap.","expected":"The actual message passes all receiver checks, one claim is recorded, the thread bootstraps the confirmed slot, and repeated acceptance creates no second claim.","invariant":"A launch receiver claims a request once only when its complete first message carries the exact stored request from the registered hub.","scenario":"From a scratch hub, confirm the default branch of a local repository with no active coordinator and use the unmodified first-message evidence from the launched thread."}

The live parts of D1 and D19 need a running T3 host. D19 and the live checks of steps 2 and 8 create threads. A Worker does that only with an authorization from the coordinator, and otherwise asks for it with `decision.required` before step 2. If no host is available, report the row as open. A fixture does not replace it.

## Execution notes (Stage 2)

- **Size.** The new production files have 1,919 lines against a planned stop limit of 1,150. The size was accepted by decision, and the limit is now 2,000 lines. All agreed functions stay.
- **Ownership.** The host wrote the skills, installer, metadata, documents and diagrams instead of Blue. Blue wrote the code of `kerrigan/`, `crossrepo/`, `communication/` and the unit tests.
- **Triage.** One round. Two defects in Blue's code: an item showed the link of the former lead until the next hub turn, and a question split over two messages did not count as shown. Five test fixtures did not match the frozen contract. A case with one altered character was added.
- **Red proof.** The repaired tests were replayed on the contract stub: 69 of 69 IDs fail there and pass on the branch.
- **D1 live part.** A message that the user typed while the scratch thread was busy gives `confirmation_queued`. The exact shown text is accepted, an altered text gives `not_shown`, and revision 2 gives `item_changed`.
- **D19 live.** A real launch into a temporary repository without `origin`: `accepted`, `bootstrap --kerrigan-request` created the slot, the repeated accept gave `already_accepted`, `--done` gave `done`, and one claim was stored. The worker thread acted as the hub in a temporary state folder, with a project list of only the sample project and an adapted transcript of the hub side, because no human typed that request.
- **Repeated runs.** Twelve race and kill tests passed 20 times in a row on macOS. The new tests also pass on Python 3.9.6.
- **Full suites.** Every suite of `CLAUDE.md` passed on commit 511b17e, 1,283 tests in `plugins/t3-workflow/tests`. Later commits change only this file.

## Verification

Run every suite of the Verification section in `CLAUDE.md` on the final commit. Then install into a temporary `--target`, run `--check` and `--uninstall` with the same target, parse all changed SVGs, and count the lines of the new production files.

## Rollback

Each phase is its own set of commits. There is no migration. Follow the order in design section 14: retire the hub, finish or dismiss what it lists, uninstall with this version, then revert.
