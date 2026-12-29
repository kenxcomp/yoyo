# Execution plan: Coordinator turn reminder and confirmed lead rotation

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-8, tests LR-01 to LR-10). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/`, `README` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes these sections through `--scope-brief`. Anything outside them is a separate task: no change of the idle predicate, the WIP cap, the CR tiers, cross-repo routing or peer inquiry, and no rotation without the user's explicit yes.

`feat/heavy-build-gate-and-stale-cancel` owns `policy/test_gate.py`. Do not change that file. That branch also edits `skills/t3-branch-dispatcher/SKILL.md`, `tests/test_install.py` and `tests/test_observation_isolation.py`. Make small additions and no reformatting in shared files. Rebase before the PR and run the affected suites again.

Accepted limits, which are not reopened:

- T3 has no conditional archive. A message or a takeover in the seconds between the last read and the archive call is found afterwards and repaired or reported, not prevented.
- Saved host evidence does not defend against a hostile process of the same user.

## Stop conditions

Stop and report `blocked-replan-required` through the result channel if:

- a host field that the design uses is missing or means something else: the ordinal in `activeRunId`, `runCount`, `watching`, `scheduledTaskId`, `boundThreadId`, `enabled`, `nextRunAt`, `blockedByPolicy`, `currentThreadId`, `createdBy`, `creationSource`, `senderThreadId`, `textTruncated`, or `next` of `t3_thread_wait`;
- a guard below cannot be made green as the design describes. Do not weaken the test;
- a change to a frozen schema (`command`, `event`, `group-command`, `group-notification`, `autonomous-state`), to `LOCK_RANKS`, or to the meaning of an existing command becomes necessary.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/lead_rotate_support.py` (host answers and a fake host), `tests/test_lead_turns.py`, `tests/test_lead_rotate.py`, `tests/test_lead_rotate_races.py`, `tests/test_lead_rotate_followup.py`, `tests/test_lead_rotate_patrol.py` | Business tests through the real scripts, real Git repositories and independent processes, under a temporary `HOME`, `T3_AUTONOMOUS_STATE_DIR` and `T3_KERRIGAN_STATE_DIR` |
| Blue | `communication/lead_rotate.py`, `communication/lead_turns.py`, `communication/lead_followup.py` if needed, `communication/{groups,group_cli,group_commands}.py`, `autonomous/patrol.py`, `scripts/t3-autonomous-state.sh`, `inquiry/{sessions,asking,answering,commands}.py`, `crossrepo/guard.py`, `retirement/phases.py`, `sidebar/archive.py`, `tests/test_lead_rotate_unit.py`, `tests/test_install.py`, isolation classes in `tests/test_observation_isolation.py`, the skills and references of step 7 | Implementation, unit tests, documentation |

The lists do not overlap. Each new production file stays below 500 lines. Existing large files get narrow hooks only. Other existing tests stay frozen. No production flag or bypass is added for tests. The fake host returns only fields that the design lists or that the fixtures `tests/fixtures/sidebar-host.json` and `tests/fixtures/cross-repo-host.json` show. Reuse `tests/patrol_support.py`, `tests/kerrigan_support.py` and `tests/sidebar_support.py` without changing them.

## Steps

1. **Freeze the contract.** Fix commands, options, output keys, outcome and reason codes, the shape of the observation file and the test IDs in the TDD contract. Record the baseline of the affected suites. Red writes the tests. Behaviour that is kept is recorded as preserved, never as Red.
2. **Turn count.** `communication/lead_turns.py`, `group lead-turn` with `--reset`, `--lead-refresh-threshold`, the three board fields (LR-01, LR-02).
3. **Transfer.** Extract the shared transfer helper from `bootstrap(takeover=True)` without a change of behaviour. The existing takeover tests stay green.
4. **Handoff.** `communication/lead_rotate.py`: `leadRotation`, `leadContinuity`, token, `prepare`, `accept`, `cancel`, `status`, the delivery after the commit, the board object (LR-03 to LR-05).
5. **Late writes and other flows.** `leadContinuity.identityRequired`, `group submit`, `--lead` in the six grouped session writes with one shell helper under the session lock, and the callers in `inquiry`, `crossrepo` and `retirement`, which pass the live lead (LR-06).
6. **Follow-up.** The plan behind `status`, `record` and `finish`. `keeps_pause` in `autonomous/patrol.py`. The state checks of `sidebar/archive.py` with the required fields as an argument (LR-07 to LR-10).
7. **Instructions.** `skills/t3-branch-coordinator/SKILL.md`, `skills/t3-autonomous-mode/SKILL.md`, `references/communication.md`, `references/sidebar.md`, `references/autonomous-mode-protocol.md`, the installer inventory, and `README.md` with `README_CN.md` of the plugin where they describe the coordinator window. `references/sidebar.md` names the new exception to its archive rule.
8. **Verify** on the final commit, as listed below.

Steps 2 and 3 are independent. Step 4 needs step 3. Steps 5 and 6 can overlap once the record is frozen.

## Test and acceptance mapping

The complete case list of each ID is in the last table of `design.md`. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC-1, AC-2 / CE-1 | `test_lead_turns.py`: LR-01, LR-02 | Baseline and milestone table, threshold validation |
| AC-3, AC-6 / CE-2 | `test_lead_rotate.py`: LR-03 | Summary and URL bounds, message builder |
| AC-4, AC-5, AC-6 / CE-2 | `test_lead_rotate.py`: LR-04, LR-05 | Token over each immutable field, evidence validator |
| AC-7 / CE-2 | `test_lead_rotate_races.py`: LR-04 races in separate processes | |
| AC-12 / CE-2 | `test_lead_rotate_races.py`: LR-06 | Shell helper |
| AC-8 / CE-3 | `test_lead_rotate_patrol.py`: LR-07 | `keeps_pause` table |
| AC-9 / CE-3 | `test_lead_rotate_followup.py`: LR-08, and one recorded run on the real host | Row validator |
| AC-10 / CE-3 | `test_lead_rotate_followup.py`: LR-09 | |
| AC-11 / CE-3 | `test_lead_rotate_followup.py`: LR-10 | Archive predicate for a former lead |
| AC-13 / CE-5 | | Isolation classes, temporary install with `--check`, all suites below |
| CE-4 | | File sizes, documentation test |
| CE-6 | Red-to-Green record for each ID | Calibration, Stage 3 review and PR evidence |

Affected behaviour that is kept: `group bootstrap` with and without `--takeover`, `board` with all present keys, `submit`, `claim`, `complete`, `notify`, `close`, Dispatcher rotation, `patrol-check` for unrotated groups and plain takeovers, all standalone sessions, `archive-worker`, tidy, `$t3-coordinator-cleanup`, Kerrigan `route`, `accept` and `reply`, peer inquiry and cross-repo routing.

## Mandatory guards

The user closed the design review with these obligations. No independent reviewer has checked the last corrections of D3, D6, D9 and D13, so their guards come first. Each test below must exist, must fail without the rule, and must be green before Stage 2 ends.

| Class | Invariant | Guard test | More cases |
| --- | --- | --- | --- |
| D1 | I-4 | LR-01: a request queued before accept or reset and run after it counts once; a waiting one does not count | Also: reports skipped through `finish`, a second `prepare` and `cancel` are counted later |
| D2 | I-1 | LR-05: a launch whose answer was lost is accepted without any registration by the old lead |  |
| D3 | I-7 | LR-07: finished pause migration, resume, schedule deleted in the same period; the replacement is enabled | Also: idle rotation, old schedule deleted, `finish --waive`, second `prepare` and `cancel`; the replacement is disabled, and a plain takeover ends enabled |
| D4 | I-5 | LR-06: takeover and close from a third thread succeed with a rotation stuck at each step |  |
| D5 | I-1 | LR-05: a thread with another role, the hub and an active retirement are refused under the existing repo_groups lock, and the group file stays byte-identical |  |
| D6 | I-8 | LR-06: late --ack with the old ID and --rebind of the former lead leave the rebound entries pending; the Dispatcher still acknowledges | Also: wrong, missing and live `--lead` for every session writer before and after a rotation, and an inquiry that spans a rotation gets one outcome |
| D7 | I-6 | LR-10: a message between the last read and the archive is found in a later turn from the stored state; status returns unarchive with the host's successful answer and ask without it |  |
| D8 | I-6 | LR-09: hub stops after storing the answer and before sending it; the words are reported and one claim exists |  |
| D9 | I-6 | LR-10: lost archive receipt, cancelled message, ask, then a takeover and a new handoff; the evidence and the question remain and nothing is unarchived automatically | Also: a second attempt is refused while the first is outstanding, and an archive by the user after a call that never ran is left alone |
| D10 | I-1 | LR-03: A, cancel, B, cancel, A is refused without a write for message and claim references |  |
| D11 | I-1 | LR-03: a queued yes and an admitted Kerrigan claim are accepted as confirmation |  |
| D12 | I-6 | LR-10: accept during the former lead's turn finishes without a new user message |  |
| D13 | I-6 | LR-08: four quiet pull requests, no patrol, the host ends the turn after every watch call; all four move, then the archive follows | Also: continuation refused, blocked, lost answer and forgotten by the host; no watch call without a proven one, and a number above the limit is refused |
| D17 | I-6 | LR-10: an instruction queued during the preparing run, followed by more text of that run, is listed and submitted at most once |  |

## Implementation checks from the design review

The rows are copied from the review ledger and are frozen. D14 names commands of an earlier revision: `advance` is now `status`, `record` and `finish`, and the queued continuation is the one-time schedule of `record --continuation`. The limit of three continuations in D13 is the limit for one pull request (`watchedPullRequests` plus 2). Leave a row open until its evidence exists.

- [x] D13 [BLOCKER] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-flow.py group lead-rotate status --group G --lead NEW --file OBS, with the returned host calls executed on the fake host, and once on the real host with a disposable open pull request.","expected":"The calls are link, watch, a read that shows watching true on the new thread, then unwatch on the old thread. Repeated status calls return no second continuation while one is outstanding. The final status has no watch step left, and finish returns the deletion of a continuation that has not run.","invariant":"I-6, R-13 and AC-9: each open watched pull request is linked and watched on the new thread, the old watch ends only after the new one is seen, and at most one continuation is outstanding and at most three are created.","scenario":"The former lead watches one open pull request and the new thread has no linked pull request. The host lists only linked rows, and a watch creates no link. The turn ends after the watch call, status runs twice before the continuation fires, and once after it."}
  - Evidence: `Watches.test_link_and_watch_then_unwatch_in_a_later_turn`, `Watches.test_continuation_numbers_go_on_up_to_the_limit` and the live run in `research/live-run.md`.
- [x] D14 [SHOULD_FIX] {"entrypoint":"Run the deployed Coordinator handoff against a disposable open PR through group lead-rotate status and advance, list_thread_pull_requests, watch_pull_request, unwatch_pull_request and the queued continuation.","expected":"The continuation observes the destination watch before removing the old one, and a complete repeat returns no remaining watch work. If a required host action or observation is unavailable, the old watch stays active and archive remains blocked.","invariant":"R-13 and AC-9 require verified replacement watch coverage before removal of the old watch, with follow-up surviving a watch-induced turn end.","scenario":"Start with one positive old-thread watch, lose the watch response, and let the watch call end the destination turn. Resume from the queued continuation on the actual execution host. Also exercise the capability-unavailable branch."}
  - Evidence: The live run covers the move on the real host, where the scheduled continuation saw the new watch first. The lost answer and the missing tool are covered on the fake host: `Watches.test_lost_answers_and_ended_turns`, `Watches.test_unreadable_or_missing_watches_change_nothing`.
- [x] D15 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-flow.py group lead-turn, followed by group board --json and group bootstrap in the same repository","expected":"Every command succeeds and lists exactly two groups. The damaged count reads as 0, and the baseline scan returns the same two records without an error.","invariant":"A counter sidecar in any state never makes a group command of the current or the baseline version fail, and never appears as a group.","scenario":"Create two groups, record a turn for one so that its sidecar exists, then damage the sidecar. Run board and a re-entry bootstrap for both groups, and run the baseline scan_groups(strict=True) on the same directory."}
  - Evidence: `Sidecar.test_sidecar_never_reaches_a_group_scan`. The scan and the board of the base commit `21fec6c` were run once on the same directory with a damaged count and list both groups.
- [x] D6 [BLOCKER] {"entrypoint":"The collect command of plugins/t3-workflow/scripts/t3-peer-inquiry.py, run by the new lead, which calls t3-autonomous-state.sh record-decision.","expected":"Exactly one outcome entry is written to the same session, with the original threadId and dedupe key. The stored audit outcome is written, and the second collect adds nothing. The same call with the former lead as --lead is refused and leaves the session file unchanged.","invariant":"I-8 and R-12: after the first accepted rotation a session write carries the ID of the live lead, and the audit data of the same session continues without a gap.","scenario":"With an enabled grouped session the former lead sends a peer inquiry and its first audit entry is written. The lead rotates. The peer then answers, and the new lead collects the reply twice."}
  - Evidence: `LateWrites.test_inquiry_across_a_rotation_gets_one_outcome`.
- [x] D6 [BLOCKER] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-peer-inquiry.py collect --lead <NEW_LEAD> --group <GROUP_ID> --event <EVENT_ID> and audit --lead <NEW_LEAD> --group <GROUP_ID>","expected":"t3-autonomous-state.sh record-decision receives --lead NEW_LEAD while preserving entry.threadId = OLD_LEAD for _find dedupe matching, succeeds with exit 0, writes the outcome decision to the autonomous session, and marks record.audit.outcome = 'written' (audit returns pending=0).","invariant":"Under I-8 and R-11/R-14, after a group has rotated (leadContinuity.identityRequired is true), the new live lead must be able to conclude autonomous audit outcome entries for peer inquiries that were opened before rotation without being rejected by t3-autonomous-state.sh record-decision --lead.","scenario":"Enable a grouped autonomous session under OLD_LEAD, open a peer inquiry with ask (persisting audit.threadId = OLD_LEAD), complete a confirmed lead rotation to NEW_LEAD (setting leadContinuity.identityRequired = true), then run peer-inquiry collect and audit as NEW_LEAD."}
  - Evidence: The same test. It reads the `audit` answer (`pending` 0) and the stored outcome `written`.

## Verification scope

During the work run the suites of the touched modules. On the final SHA run, from the repository root, the suites of `CLAUDE.md` that belong to T3 Workflow:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
python3 -B -m unittest discover -s plugins/t3-workflow/observability
python3 -B -m unittest discover -s plugins/t3-workflow/retry
python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks
node --test plugins/t3-workflow/tests/test_autonomous_panel_web.mjs
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
bash plugins/t3-workflow/scripts/test-t3-handoff.sh
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py test_lead_turns test_lead_rotate test_lead_rotate_races test_lead_rotate_followup test_lead_rotate_patrol test_lead_rotate_unit
```

Then install into a temporary directory with `scripts/install-skills.sh --target DIR`, and run the same target with `--check` and `--uninstall`.

The real host run of LR-08 (D14) uses disposable threads and one disposable pull request. Never use a real coordinator, group or pull request for it. The run is mandatory: the user closed the design review on this condition. Stage 2 is not complete without its recorded evidence. If the execution host lacks a watch tool, test the unavailable branch and report `decision.required` instead of completing the stage.

## Rollback

Revert the merge commit. No record is edited. Cancel pending handoffs and finish accepted ones first. If that is not possible, an older version reads the group as after an ordinary takeover: its `patrol-check` finishes the schedule as enabled, and the watches and the archive are done by hand.
