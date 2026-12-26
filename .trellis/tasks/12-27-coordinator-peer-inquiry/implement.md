# Execution plan: bounded peer inquiry and safe stale-resource release

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-16, acceptance map in section 15). Paths are relative to `plugins/t3-workflow/` unless they start with `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim in English. Stage 3 passes those three sections through `--scope-brief`. Anything outside them is a separate task.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/peer_inquiry_support.py`, `tests/test_peer_inquiry.py`, `tests/test_peer_inquiry_release.py`, `tests/test_routing_diagrams.py` | Business tests through the real CLI, `scripts/t3-flow.py`, `scripts/t3-autonomous-state.sh`, real Git and real short-lived processes |
| Blue | `scripts/t3-peer-inquiry.py`, `inquiry/`, `crossrepo/host.py`, `communication/group_commands.py`, `autonomous_audit/panel.py` and its page, `scripts/install-skills.sh`, `tests/test_peer_inquiry_unit.py`, `tests/test_install.py`, `references/`, `skills/`, READMEs, `docs/agent-architecture.md`, the four routing SVGs | Implementation, unit tests, documentation |

The lists do not overlap. Blue may change `tests/test_install.py` only to add the new runtime files. All other existing tests stay frozen.

Red tests call only the command line, the message shapes and the reason codes. These are frozen in step 1, before Red and Blue start. Tests that need a barrier inside `answer` use wrappers for `git`, `lsof` and `ps` on `PATH`, or a slow journal directory sync through a test-only patch in a child process. No production flag is added for tests.

## Steps

### Phase A: nothing in this phase can release a resource

1. Write `references/peer-inquiry.md`: commands, options, message shapes, statuses, reason codes, limits. Freeze the test IDs of the table below in the TDD contract.
2. Red writes the tests and records the baseline. New behavior is Red because the CLI does not exist. Retained behavior (existing suites, `group submit` of ordinary choices and steers) is recorded as preserved, never as Red.
3. Blue: `wire.py` (canonical ID, closed shapes, `reserved`), `journal.py`, `register` with its one-way change to `keep`.
4. Blue: `peers.py` and the shared inspection function in `crossrepo/host.py`. Run all `test_cross_repo*` suites at once.
5. Blue: `ask` and `collect`. Order in `ask`: reserve with audit identity, audit entry, mark ordered, print one send.
6. Blue: `answer` without a release function: admission, facts, `in_use`, `idle_retained`, `not_owned`, `declined`.
7. Blue: the check in `group submit` and the audit join in the panel.
8. Checkpoint: Phase A tests are green, and `answer` cannot send a signal or rename a file. Commit.

### Phase B: release

9. Blue: `gates.py` as a pure function, with one unit test per condition.
10. Blue: `release.py`: the shared `repo_groups` and slot locks, the budget, the second evaluation, then the lockfile action with rename, index check and restore.
11. Blue: the port action with `pidfd` or `kqueue`. It is written last because it cannot be undone.
12. Merge Red first, confirm Red, merge Blue, confirm Green for each ID. Run the release tests 20 times in a row on macOS.

### Phase C: documents and proof

13. Skills, references, the launch card line, and the cleanup step for registered resources.
14. READMEs in both languages, the ADR and the four routing SVGs. The business-flow SVGs stay unchanged, and the ADR says why.
15. Installer list and `tests/test_install.py`. Remove each new runtime file once and confirm that the installer check fails.
16. Run the verification below on the final commit.

## Test and acceptance mapping

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1, AC2 | `test_peer_inquiry.py`: discovery over streams and projects, damaged and missing evidence | Outcome table in `test_peer_inquiry_unit.py` |
| AC3, AC4 | `test_peer_inquiry.py`: three resource kinds, an unknown kind and a fact; every refused message | Alias table of the canonical ID, closed shapes |
| AC5, AC6 | `test_peer_inquiry.py`: one send for each event, one answer for each inquiry, replies that change nothing | State table of `collect` |
| AC7 | `test_peer_inquiry_release.py`: one full pass for each adapter, and the refusals that need real processes | One case per gate condition |
| AC8 | `test_peer_inquiry_release.py`: all barriers of design section 15, unchanged Git state | Restore after a failed index check |
| AC9 | `test_peer_inquiry.py`: limits, deadline, lost run ID, cut text | Range of the wait option |
| AC10 | `test_peer_inquiry.py`: real session script, real `group submit`, `permit` and Worker `prepare` | Panel join |
| AC11 | `test_peer_inquiry_release.py`: kill after `releasing` | Journal state table |
| AC12 | `test_routing_diagrams.py` | Rendered SVGs, inspected by eye |
| AC13 | Every suite in `CLAUDE.md` | – |

Affected retained behavior: `group submit` for all other commands, cross-repo discovery and handoff, `group board`, `group close`, `t3-sidebar.py`, the retirement preflight, the session script and the panel for sessions without inquiries.

## Implementation checks from the design review

- [ ] D1 [BLOCKER] {"entrypoint":"python3 -B scripts/t3-peer-inquiry.py answer --lead THREAD --group ID --projects FILE --own-read FILE","expected":"The reply carries the inquiryId of run 2, and the journal has no new entry for run 3. The old read gives evidence_required or exit 2 and no reply text","invariant":"answer handles exactly the inquiry of the owner's currently running run, from a read that is at most 60 seconds old","scenario":"The own thread read holds an answered inquiry in run 1, the running inquiry in run 2 and a queued inquiry in run 3. Repeat with a read file older than 60 seconds"}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"python3 -B scripts/t3-peer-inquiry.py answer, together with a concurrent python3 -B scripts/t3-flow.py group write command on the same group","expected":"answer returns declined for lack of time without a releasing entry or a signal, and the concurrent group command succeeds without 'group lock busy'","invariant":"The owner's release check holds the group lock for less time than the five-second wait of a group writer","scenario":"lsof and ps are replaced on PATH by versions that each take 1.9 seconds, and the listener has two ancestors"}
- [ ] D17 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-peer-inquiry.py answer, together with a concurrent python3 -B plugins/t3-workflow/scripts/t3-flow.py group submit on the same group","expected":"answer releases both locks within the budget, stores aborted, sends no signal and moves no file. The concurrent group submit succeeds without 'group lock busy'","invariant":"Between taking the group lock and releasing it, every subprocess of answer is limited by the remaining part of the three-second budget, and exhaustion ends without an action","scenario":"All four gates pass in the first evaluation. A git wrapper on PATH then sleeps for six seconds on every call that starts after answer has taken the group lock"}

The two D17 rows are separate scenarios. The first has slow probes, the second a slow Git after the locks.

## Mandatory guards from the design review

Review stopped at its limit of five rounds. The last design revision (D4, D12, D16, D19, D21) had no independent re-review. **These guards are therefore conditions for Stage 2, not suggestions.** If one cannot be made green as the design describes, stop and report plan drift. Do not weaken the test.

- [ ] D1, I-12: test_peer_inquiry.py: own read with an answered, a running and a queued inquiry, an old read, and an ineligible source lead
- [ ] D2, I-5: test_peer_inquiry_release.py: an unregistered PID file and an unregistered listener in the task worktree are never released
- [ ] D3, I-6: test_peer_inquiry_release.py: a replaced process gets no signal and a replaced file never moves
- [ ] D4, I-6: test_peer_inquiry_release.py: a real worktree binding by another stream during the journal sync
  - Expected: No action, contradictory ownership reported. Also run an ordinary test started from a cleaned-up worktree before the last probe: `in_use` with `worktree_in_use`.
- [ ] D5, I-5: test_peer_inquiry_unit.py: archived Worker with a count above, equal to and below the ordinal, also after a cancelled message
- [ ] D6, I-15: test_peer_inquiry.py: resume through real submit, permit and Worker prepare under a grouped, a standalone and no session
- [ ] D7, I-5: test_peer_inquiry_unit.py: an active direct thread in the worktree, a standalone flow record and a second project of the repository
- [ ] D8, I-11: test_peer_inquiry.py: a repeated ask orders no second send after a restart, a lost result, a timeout and a changed target
- [ ] D9, I-13: test_peer_inquiry.py: marker or conflicting reply behind the newest page, and a permanently cut text
- [ ] D10, I-13: test_peer_inquiry.py: a reply before another message, a split reply, a repeated reply and two different replies
- [ ] D11, I-13: test_peer_inquiry.py: a delay before the send, during the journal write and before the last read gives no late send, action or resume
- [ ] D12, I-15: test_peer_inquiry.py: real group submit refuses a reserved steer and a reserved choice with leading white space
  - Expected: Both are refused. An ordinary steer and an ordinary choice still pass.
- [ ] D16, I-14: test_peer_inquiry.py: stop after the real record-decision commit, then disable or replace the session and retry
  - Expected: For `ask` and for `answer`: one row, one outcome, under the original session.
- [ ] D17, I-8: test_peer_inquiry_release.py: slow git, lsof and ps after the lock with a concurrent real group writer
  - Expected: The writer succeeds, on the same group and on another stream.
- [ ] D18, I-7: test_peer_inquiry_unit.py: .nvmrc and JSON data files are never accepted as a lockfile for a release
- [ ] D19, I-5: test_peer_inquiry.py: a completed task registers its QA listener as keep during a real settlement
  - Expected: The record still names the task, the answer is `idle_retained`, no signal.
- [ ] D20, I-16: test_peer_inquiry_unit.py: alias table over ask, register, discover, answer and the releasing lookup
- [ ] D21, I-7: test_peer_inquiry_release.py: git add finished during the journal sync, and git add still running at the rename
  - Expected: A slow clean filter keeps the second one open. File and index stay intact, and no action is reported.

Further invariants, covered by the acceptance table: I-1 and I-9 (AC4), I-2 (AC6), I-3 (AC5), I-4 (AC11), I-10 (AC10 and the existing cross-repo suites).

## Verification

Smallest scope while working: the new test files, then `test_cross_repo*`, `test_groups.py`, `test_flow.py` and `test_autonomous_*`. On the final commit run every command of the Verification section in `CLAUDE.md` from the repository root, without changed assertions.

- [ ] Release tests: 20 passes in a row on macOS, stop at the first failure.
- [ ] No process, port or lock of a test is left behind.
- [ ] Every new production file has fewer than 500 lines. Report the total against the estimate of 1,050 to 1,150.
- [ ] All four SVGs rendered and inspected in both languages.
- [ ] Linux: the `pidfd` path. Without a Linux run, report it as not verified. Do not install or start a container runtime for it.
- [ ] Live check with two real coordinators: does the send return the run ID, and how long does an answer take. It needs two active groups and the installed new version, so it may not be possible in Stage 2. Then report it as not verified. Start no thread for it without authorization.

## Stop conditions

- A guard above contradicts the design: report plan drift.
- The production size goes above 1,300 lines: stop and report. First cut the simulator observer.
- A change to a closed schema, a lock rank, an existing output key or `t3-cross-repo.py` seems necessary: stop and report.
- A test would stop a process that it did not start itself: do not run it.

## Delivery and rollback

Commit Phase A, Phase B and Phase C separately, so that the release can be reverted alone (design section 14). Stage 2 ends after calibration. Stage 3 runs `/t3-cr-loop` with tier `standard` and opens a PR against `main`. No merge and no cleanup without a new authorization.
