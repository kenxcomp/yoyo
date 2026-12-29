# Execution plan: Autonomous idle pause and activity resume

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-6, the check table, the acceptance table). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes these sections through `--scope-brief`. Anything outside them is a separate task: no lead rotation or turn reminders, no change of risk rules, decision audit, standing rules or merge gates, no change of the WIP cap.

`feat/heavy-build-gate-and-stale-cancel` owns `policy/test_gate.py`. Do not change that file. Make small additions and no reformatting in shared files. Rebase before the PR and run the affected suites again.

The design review was closed by a user decision after six rounds (`dispose_and_close_review`). This limit is accepted and is not reopened:

- (D26) A person continues a finished task by hand, that turn stops between opening a pull request and writing its receipt, and the lead's turn also stops between the pause call and its check. The pull request is then found by the next command, message or status request that leads to a check. No hook is added to the publication path. The protocol reference names this limit.

## Stop conditions

Stop and report `blocked-replan-required` through the result channel if:

- the host answers differ from the section "Host facts" of the design in a field that the check uses;
- a guard below cannot be made green as the design describes. Do not weaken the test;
- a change to a frozen schema (`command`, `event`, `group-command`, `group-notification`), to the lock order or to the refusal of `bind-schedule` becomes necessary.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/patrol_support.py` (stateful fake scheduler and pull request host), `tests/test_patrol_idle.py`, `tests/test_patrol_resume.py`, `tests/test_patrol_recovery.py`, `tests/test_patrol_lifecycle.py` | Business tests through the real scripts, real Git repositories and independent processes under a temporary `HOME` and `T3_AUTONOMOUS_STATE_DIR` |
| Blue | New package `autonomous/`, `scripts/t3-autonomous-patrol.py`, `scripts/t3-autonomous-state.sh`, `scripts/t3-flow.py`, `communication/{group_cli,groups,reconcile}.py`, `retirement/{evidence,preflight}.py`, `autonomous_audit/`, `references/autonomous-state.schema.json`, `scripts/install-skills.sh`, `tests/test_patrol_unit.py`, `tests/test_install.py`, `scripts/test-t3-autonomous-state.sh`, `tests/test_autonomous_panel_web.mjs`, isolation classes in `tests/test_observation_isolation.py`, skills and references of step 7 | Implementation, unit tests, documentation |

The lists do not overlap. Each new production file stays below 500 lines. Existing large files get narrow hooks only. Other existing tests stay frozen. No production flag or bypass is added for tests. The fake scheduler returns only the fields that the design lists as measured.

## Steps

1. **Freeze the contract.** Fix commands, options, answer names, output keys, reason codes, file shape of `patrol-check --file` and test IDs in the TDD contract. Record the baseline of the affected suites. Red writes the tests. Behaviour that is kept is recorded as preserved, never as Red.
2. **Evidence.** `autonomous/idle.py` and `autonomous/pr_evidence.py`: five dimensions, snapshot digest with the pull request sources, the list of reads, the validator. Turn the body of `reconcile.list_candidates` into a function over a given group record.
3. **Transitions.** `autonomous/patrol.py`, the CLI, the schema fields, `patrol-check` and `resolve-pending`, with the lock and write order of I-2 and I-4.
4. **Hints.** `patrol.attach` at the end of `group_cli.dispatch_group`, the notification with its ID, the Worker wake in `_emit_worker_delivery_meta`, the hint of `queue-pending` and `record-patrol`.
5. **Ownership and closing.** Rebind, takeover by transfer count, `disable`, the refusal of `group close`, retirement evidence and blockers.
6. **Views.** `status`, `show`, `enable`, the Markdown report, the live panel, the offline page, `session_row` and the bridge row.
7. **Prompt and instructions, last.** Nothing pauses before this step. Patrol prompt template, `skills/t3-autonomous-mode/SKILL.md`, `references/autonomous-mode-protocol.md`, `skills/t3-branch-coordinator/SKILL.md`, one rule in `skills/t3-branch-dispatcher/SKILL.md`, `references/standing-rules.md`, `references/native-ui-bridge.md`, the installer inventory, and `README.md` with `README_CN.md` of the plugin where they describe the hourly patrol. Include the ACP fallback, the upgrade of stored prompts, the rollback steps and the limit D26.
8. **Verify** on the final commit, as listed below.

Steps 2 and 3 come first. Steps 4, 5 and 6 can overlap once the transitions are frozen.

## Test and acceptance mapping

The complete case list of each row is in the acceptance table of `design.md`. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC-1 / CE-1 | `test_patrol_idle.py`: the full round trip from five zeros to `idle_paused` | Counts and digest |
| AC-2 / CE-1, CE-2 | `test_patrol_idle.py`: each dimension, each damaged input, each URL source, the bounded reads | Validator and source table |
| AC-3 / CE-2 | `test_patrol_resume.py`: key per command and role, status step, Worker wake | Hint without a flow read |
| AC-4 / CE-2 | `test_patrol_resume.py`: barrier tests around intent, scan, host call and check | Transition table |
| AC-5 / CE-3 | `test_patrol_recovery.py`: host errors, lost answers, second message, rotation, rebind | Notification ID table |
| AC-6 / CE-3 | `test_patrol_lifecycle.py`: disable, close, retirement | Blocker table |
| AC-7 / CE-3 | `test_patrol_lifecycle.py`: old live and archived fixtures, byte-identical | `session_row` defaults, panel texts |
| AC-8 | `test_patrol_recovery.py`: takeovers. `test_patrol_lifecycle.py`: sessions that get no key | Transfer count table |
| AC-9 / CE-5 | `test_patrol_lifecycle.py`: prompt upgrade and rollback | Isolation classes, temporary install with `--check`, all suites of `CLAUDE.md` |
| CE-4 | | File sizes, documentation test |
| CE-6 | Red-to-Green record for each ID | Calibration, Stage 3 review and PR evidence |

Affected behaviour that is kept: hourly patrols while work exists, `enable`, `bind-schedule`, `record-patrol`, `record-decision`, `queue-pending`, `disable` with its cleanup receipt, all standalone sessions, `group submit`, `claim`, `notify`, `reconcile`, `board`, `close`, `bootstrap`, settlement, retirement, and the shape of `T3_FLOW_DELIVERY_JSON`.

## Implementation checks from the design review

Copied verbatim from the ledger. They are mandatory in Stage 2.

- [ ] D24 [SHOULD_FIX] {"entrypoint":"bash plugins/t3-workflow/scripts/t3-autonomous-state.sh (patrol-check, queue-pending) and python3 -B plugins/t3-workflow/scripts/t3-flow.py (result, group close, group submit)","expected":"Zero lock_rank_guard violations or flock deadlocks; in (1) either pause returns busy or Worker stderr/transport delivers Dispatcher wake; in (2) either group close succeeds and pause refuses closed group, or pause writes intent and group close refuses naming disable; in (3) queue-pending exits 0 and emits PATROL_HINT_JSON with fd 9 released.","invariant":"I-2 and I-4: pause writes intent under autonomous_session -> group(LOCK_EX) before scanning; concurrent Worker receipt either blocks pause or sees intent and wakes Dispatcher; concurrent group close either commits before pause (causing pause refusal) or sees intent and refuses close; queue-pending closes fd 9 before calling the Python helper without lock deadlock.","scenario":"Run barrier-synchronized subprocesses interleaving (1) patrol-check pause final scan against Worker result without --deliver, (2) patrol-check pause against group close --force, and (3) queue-pending on a session with an active patrolOperation."}
- [ ] D9 [BLOCKER] {"entrypoint":"t3-autonomous-state.sh patrol-check --group --target-ref --session --lead, first without and then with --file","expected":"The first answer requires pull_request_read for that URL. With state open in the file the answer is busy, names openPullRequests, and returns no pause call.","invariant":"Every pull request URL that a group-owned record carries is part of the required observation, whatever kind of record holds it.","scenario":"An otherwise idle group has one settled remote-legacy task. The only trace of its open pull request in another repository is prUrl in a delivered milestone, and the thread listing is empty."}

## Mandatory guards from the design review

**These guards are conditions for Stage 2, not suggestions.** No reviewer has seen the last edit of D25, so its guard is the first independent check. The Red author writes it from `design.md` before the implementation is visible.

- [ ] D1, I-3, `tests/test_patrol_recovery.py`: A lost or late answer never settles an operation: only a schedule state that the fake host reports for it changes the session (AC-4, AC-5)
- [ ] D2, I-2, `tests/test_patrol_resume.py`: Real Worker result and Dispatcher entrypoints: the message is acknowledged, the lead stops before the enable call, a second work event brings the lead back and the schedule is restored; a settled operation without work sends nothing (AC-4, AC-5)
- [ ] D4, I-5, `tests/test_patrol_recovery.py`: Real bootstrap A to B to A with B held before its creation and a lost answer: A waits before rebind and before cleanup, then exactly one schedule exists in the window of A, or zero after disable (AC-6, AC-8)
- [ ] D5, I-3, `tests/test_patrol_recovery.py`: An enable that stops after the creation, or loses its answer, adopts its first schedule at the next check and leaves exactly one (AC-5)
- [ ] D6, I-3, `tests/test_patrol_resume.py`: A late enable after a newer pause ends in one patrol and one new pause, and an answer to an old operation writes nothing (AC-4)
- [ ] D7, I-3, `tests/test_patrol_recovery.py`: Take over a busy session, stop after the deletion, run only group submit: settle is returned and recovery ends with one schedule in the new window; a healthy re-entry returns no key (AC-8)
- [ ] D8, I-2, `tests/test_patrol_resume.py`: A real Worker result without --deliver during an operation wakes the Dispatcher, and with --no-send returns the wake as a host call (AC-3, AC-4)
- [ ] D9, I-1, `tests/test_patrol_idle.py`: Each URL source alone, including an acknowledged milestone and a worktree crState without receipt, blocks the pause while the pull request is open (AC-2)
- [ ] D13, I-5, `tests/test_patrol_lifecycle.py`: group close, also with --force, is refused while an operation exists, also in a barrier race with a pause, and works after disable (AC-6)
- [ ] D14, I-2, `tests/test_patrol_recovery.py`: Real group notify --deliver: acknowledge the first message, stop the lead, let another Dispatcher turn see work, assert a new deliverable message; repeat after bind-dispatcher --rotate (AC-5)
- [ ] D15, I-1, `tests/test_patrol_idle.py`: An open pull request that is linked only to a previous lead blocks the pause (AC-2)
- [ ] D17, I-4, `tests/test_patrol_resume.py`: With an open command the hint reads no flow record and no worktree, and a failing hint leaves the answer and exit code unchanged (AC-3)
- [ ] D18, I-2, `tests/test_patrol_resume.py`: A second check of an already paused schedule keeps the operation when a receipt arrives meanwhile (AC-4)
- [ ] D19, I-1, `tests/test_patrol_resume.py`: A real workflow-state patch adds a published URL as the only trace, once before the final scan and once between the pause call and its check: the first withholds the pause, the second asks for fresh evidence (AC-4)
- [ ] D25, I-3, `tests/test_patrol_resume.py`: Both submit forms from standard input, with a matching --lead and without it: unchanged admission, the enable call only for the verified lead, and a check that the lead can run and another thread cannot (AC-3)

Adopted classes without a named guard are covered as follows:

- [ ] D3, I-6: `tests/test_patrol_idle.py`: 40 settled tasks and two settled cross-repo tasks cost exactly the stated reads.
- [ ] D10, I-4: `tests/test_patrol_resume.py`: every row of the output table, with fd 9 released.
- [ ] D11, D12: `tests/test_patrol_lifecycle.py`: schema, heartbeats beside `patrols[]`, resolved Checklist B entry, the text "found idle" in each view.
- [ ] D16: `tests/test_patrol_lifecycle.py`: a stored previous prompt is replaced in place, and a paused schedule stays paused.
- [ ] D20, I-3: `tests/test_patrol_recovery.py`: a failed pause gives no second pause call in the same check, and the rollback ends enabled with the previous prompt.
- [ ] D21, D22, D23: `tests/test_patrol_resume.py` for standard input and the status step, `tests/test_patrol_recovery.py` for a rebind from `idle_paused`.
- [ ] D26: a documentation test finds the named limit in `references/autonomous-mode-protocol.md`.

## Verification

From the repository root, while working: the `test_patrol_*.py` files, `test-t3-autonomous-state.sh`, `test_autonomous_*.py`, `test_autonomous_panel_web.mjs`, `test_flow.py`, `test_groups.py`, `test_project_groups.py`, `test_reconcile.py`, `test_standing_groups.py`, `test_transport.py`, the `test_retirement_*.py`, `test_native_bridge*.py` and `test_cross_repo*.py` files, `test_install.py` and `test_observation_isolation.py`. On the final commit: every command in the Verification section of `CLAUDE.md`, the isolation acceptance runner for the new test files by name, and `install-skills.sh` with a temporary `--target`, then `--check` and `--uninstall`.

No `REVIEW.md` exists, and no rule entry was requested.

## Rollback

Follow the section "Rollback" of `design.md` while the new code is still installed, then revert the source.
