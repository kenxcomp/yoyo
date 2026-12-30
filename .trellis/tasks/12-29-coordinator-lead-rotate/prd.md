# PRD: Coordinator Turn-Count Reminder and One-Click Seamless Lead Rotation

Target branch: `main`. Baseline: `21fec6c6311f2fb44d93910486ef1b785b58cafb`. Workflow tier: full TDD. CR tier: high-risk. Implementation and publishing are authorized.

The sections "Goal", "Problem & User Scenario", "Locked Decisions", "Non-Goals" and "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Goal

Implement Coordinator Turn-Count Reminder & One-Click Seamless Lead Rotation (`coordinator-lead-rotate`, PR-2 of the Coordinator context-hygiene initiative) so long-running `t3-branch-coordinator` Main Windows gently prompt the user after accumulating turns (default 20) and can hand off ownership cleanly to a fresh Coordinator thread without losing any Project Group state, model settings, Dispatcher, running Workers, Autonomous Mode patrol schedule, watched PRs, or Kerrigan bindings.

## Problem & User Scenario

Even with a separate background Dispatcher and PR #59's Autonomous Mode idle auto-pause, an active Coordinator Main Window accumulates dozens of user interactions, decisions, and milestone turns across multi-PR sessions, causing context bloat and repeated compaction. Today, switching to a fresh Coordinator thread requires manually opening a new thread, hitting a `--takeover` ownership conflict, manually migrating any active Autonomous Mode scheduled task (`bindToCurrentThread: true`), manually re-watching open PRs, and manually unpinning/archiving the old thread.

## Locked Decisions

1. Gentle Lead Turn Counter & Reminder (`leadRefreshDue`, Default Threshold = 20):
   - Track accumulated Main Window lead turns/interactions per Project Group (e.g., `leadTurnsSinceRotate` and configurable `leadRefreshThreshold`, defaulting to `20`, analogous to Kerrigan's `refreshDue`).
   - Expose `leadRefreshDue` (boolean), `leadTurnsSinceRotate`, and `leadRefreshThreshold` cleanly on `group board` output.
   - Reset the counter to `0` on successful lead rotation (or explicit reset), while preserving full backward compatibility for existing Project Group JSON records that lack these fields.
   - Instruct `t3-branch-coordinator` to add a brief, non-intrusive reminder when `leadRefreshDue` is true (never blocking work or auto-rotating without explicit user confirmation).
2. Two-Phase Split-Brain-Safe One-Click Lead Rotation (`group lead-rotate prepare / accept / cancel` + `T3_LEAD_HANDOFF_V1`):
   - Triggered ONLY after explicit user confirmation.
   - **Phase 1 (`prepare`)**: Old Coordinator records a durable, verified pending handoff token (`handoffId`, `fromLeadThreadId`, `groupId`, `targetRef`, `stream`, `launchClientRequestId`, concise handoff summary, open watched PR URLs if any, and current Autonomous session metadata if active) on the Project Group and launches a clean new Coordinator thread via `t3_thread_launch` (inheriting project/model/modes and workspace strategy, with first message starting with `T3_LEAD_HANDOFF_V1 <handoffId>`).
   - **Zero Split-Brain Guarantee**: Until the new thread completes `accept`, the old Coordinator remains the sole active `leadThreadId`. If launching the new thread fails, times out, or crashes before `accept`, the old Coordinator remains completely valid and can either retry idempotently (`launchClientRequestId`) or safely `cancel` the pending handoff.
   - **Phase 2 (`accept`)**: The new Coordinator thread reads `T3_LEAD_HANDOFF_V1 <handoffId>`, verifies `handoffId`, `fromLeadThreadId`, `groupId`, and thread identity (rejecting forged, expired/cancelled, replayed, or foreign-thread handoffs fail-closed), and atomically transfers ownership without a manual `--takeover` conflict error — preserving immutable `groupId`, `groupScopeId`, model settings, policy preferences, `activeDispatcherThreadId`, `epoch`, all in-flight tasks/commands/decisions, and atomically rebinding pending Lead `outbox[]` entries (`rebind_lead_outbox`) + flushing pending Lead deliveries.
3. Seamless Migration of All Surrounding Bindings & Old-Thread Archival:
   - **Autonomous Mode Patrol Migration (Compatible with PR #59 `idle_paused`)**: If the Project Group has an active Autonomous session (`ACTIVE=1`), smoothly migrate the thread-bound scheduled patrol to the new Coordinator thread (preserving the exact same `sessionId`, decision audit log, `allowMergeTargets`, and `patrolState`: delete old thread's `SCHEDULED_TASK_ID`, create + bind the new thread's `SCHEDULED_TASK_ID`, and preserve `enabled=false` if `patrolState == idle_paused` or `enabled=true` if `active`, with safe recovery if schedule cleanup/rebind partially fails).
   - **Watched PR Handoff**: Transfer responsibility for open watched PRs cleanly (unwatch on old thread / link+watch on new thread as appropriate so PR webhook wakeups reach the new Coordinator instead of waking an archived thread).
   - **Kerrigan & Sidebar Handoff**: Keep Kerrigan inbox items/claims seamlessly owned by the new lead (compatible with existing `kerrigan` lead takeover rules), pin the new Coordinator thread at top level, and **automatically unpin and archive the old Coordinator thread** ONLY AFTER atomic `accept` succeeds (leaving full history intact for inspection).
4. Clean Modular Implementation & Doc Sync:
   - Place the new lead-rotation state machine, token verification, and handoff helpers in a dedicated cohesive module `plugins/t3-workflow/communication/lead_rotate.py` with thin wiring in `communication/groups.py`, `scripts/t3-flow.py`, and `scripts/t3-autonomous-state.sh` (do NOT bloat `groups.py` or `t3-autonomous-state.sh`).
   - Sync `plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md`, `plugins/t3-workflow/references/communication.md`, `plugins/t3-workflow/references/sidebar.md`, and `plugins/t3-workflow/references/autonomous-mode-protocol.md` cleanly.

## Non-Goals

- Do NOT change PR #59's idle auto-pause predicate or behavior (except ensuring clean compatibility with `idle_paused` during lead rotation).
- Do NOT change machine-wide coding Worker WIP cap logic (PR #57), CR tier rules (PR #56), or `policy/test_gate.py` (in-flight Task C).
- Do NOT trigger automatic lead rotation without explicit user confirmation.
- Do NOT alter cross-repo routing or peer-inquiry contracts.

## Remaining Assumptions

- Classify any new test files in the metrics isolation guard (PR #53).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Required Completion Evidence

- CE-1: New Red-to-Green unit and integration tests proving lead turn counting and leadRefreshDue threshold (default 20, configurable, reset on rotation, backward-compatible with legacy group records)
- CE-2: New Red-to-Green tests proving two-phase lead-rotate prepare/accept/cancel atomicity and split-brain safety (old lead stays active until accept, failed launch can retry or cancel safely, forged/cancelled/replayed/foreign accept rejected fail-closed, immutable groupId/groupScopeId/Dispatcher/workers/outbox preserved and rebound)
- CE-3: New Red-to-Green tests proving seamless migration of active Autonomous sessions (preserving sessionId, audit log, and PR #59 idle_paused vs active schedule state), watched PR handoff metadata, Kerrigan ownership continuity, and post-accept sidebar pin/unpin+archive steps
- CE-4: New lead-rotation logic cleanly isolated in plugins/t3-workflow/communication/lead_rotate.py with SKILL.md and reference docs synced
- CE-5: Existing regression suites (t3-workflow Python and shell suites including test-t3-autonomous-state.sh, metrics isolation guard, replay verify-baseline, and install-skills.sh --check) pass cleanly on FINAL_SHA
- CE-6: Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=high-risk) converged cleanly, and GitHub PR opened against main with verified head == VERIFIED_SHA

## Verified Codebase Facts

Paths are relative to `plugins/t3-workflow/` at the baseline. Designers must verify what they build on.

- F-1. **Scripts and the host.** Scripts can only send a message, through `communication/transport.py` (`deliver_group_outbox`, `t3 thread send`). Launching, archiving, pinning, watching and scheduling are host tools that only an agent can call. A script returns `hostCall` (`{"tool", "args"}`) and the command that records the outcome. An agent can stop between any two steps, so each host-dependent transition needs a durable, repeatable step.
- F-2. **Host tool contracts.** `t3_thread_launch` takes `title`, `message`, `clientRequestId`, `workspaceStrategy` (`root`, `existing_worktree` with `worktreePath`, `worktree`), optional `modelSelection`, `runtimeMode`, `interactionMode`, and inherits project, model and modes of the caller. Repeating it with the same `clientRequestId` is the retry, and `t3_thread_list(clientRequestId)` finds the launch (a miss may be in flight). T3 drops a repeated ID only within one provider session of the caller (`is_recent_send` in `communication/group_store.py`), so a later repeat can start a second thread. `watch_pull_request`, `unwatch_pull_request` and `link_pull_request` accept an explicit `threadId`. `watch_pull_request` tells the caller to end its turn. `list_thread_pull_requests` lists links; its description promises no watch state. `schedule_task` with `bindToCurrentThread: true` binds only to the calling thread, so only the new lead can create its schedule. `t3_thread_organize` acts on any thread. Archiving cancels queued messages of the thread, and the host has no conditional archive (`references/sidebar.md` section 5).
- F-3. **Group record.** `communication/groups.py` `bootstrap(takeover=True)` appends `{threadId, replacedAt}` to `previousLeads`, sets `leadThreadId` and `leadLink`, and calls `rebind_lead_outbox`, all in one `group_transaction` under `repo_groups_lock`. `kerrigan.registry.check_bootstrap` and `refuse_hub` guard a new lead. `bootstrap` refuses a thread that already leads another active group. `validate_group_record` ignores unknown fields. `refreshThreshold` and `completedOpsSinceRefresh` already exist and belong to the Dispatcher. They must stay separate from the lead counter.
- F-4. **Ownership periods.** `len(previousLeads)` names the ownership period for `autonomous/session.py` (`takeovers`, `has_open_takeover`, `former_leads`) and `scripts/t3-autonomous-state.sh` (`transfers`). `kerrigan/inbox.py` (`belongs`), `sidebar/records.py` (former lead role), `autonomous/pr_evidence.py` (links of former leads) and `retirement/scope.py` read the same list. A rotation that does not append exactly one entry breaks them.
- F-5. **Lead turns.** `group board` is strictly read-only (I-14), so a read cannot count. The harness hook `scripts/t3-reporting-guard.py hook --event prompt-bind|lead-bind|stop` runs in each turn, but only where the user installed hooks. `prompt-bind` receives prompts, session binding knows role and thread, and `stop` has a `turnKey`. Hook handlers must stay fast and fail open. Hooks are not guaranteed in every harness (Antigravity `PreInvocation` can fire several times per turn), and one turn can run several group commands. Automatic messages (patrol, Dispatcher notification) are turns too.
- F-6. **Bind tokens.** `policy/stop_guard.py` derives HMAC bind headers. `bootstrap` prints `T3_FLOW_BIND_TOKEN=[t3-bind:lead:...]` on stderr, and the lead-bind hook binds the new session with it. A lead binding is invalid once `leadThreadId` differs. The stop guard reports `lead_outbox_unacked` debt for the lead.
- F-7. **Patrol takeover exists.** After an ownership change `autonomous/patrol.py` `patrol-check` already answers `wait` (a former lead is still in a turn), `takeover` (`delete_scheduled_task`), `rebind` (lookup, adopt or create) and settles with `active`. `_new_operation(REBIND)` sets `patrolState` to `active`, and `_adopt` refuses a disabled schedule. So today a takeover of an `idle_paused` session always ends with an enabled schedule, which Locked Decision 3 does not allow for a rotation. `autonomous/hints.py` treats an open takeover as a settle debt of the lead.
- F-8. **Other session fields.** The session record also stores `coordinatorThreadId`, `coordinatorLink` and `coordinatorKey` (written at `enable`). `status` prints the first, the report prints the link, and `crossrepo/guard.py` uses the link as a fallback.
- F-9. **Lock order.** `LOCK_RANKS` in `communication/group_store.py`: `workflow_state -> project_enable -> autonomous_session -> repo_groups -> group -> task -> standing_rules -> standard_evidence`. `lock_rank_guard` raises on a violation. The Kerrigan state has its own lock in `kerrigan/store.py`, and `bootstrap` checks it while it holds `repo_groups`.
- F-10. **Kerrigan.** `kerrigan/inbox.py` `_refresh` moves items and claims to the current lead on the next hub turn, and ends replies and requests that were still on the way to the former lead with `lead_changed`. Nothing is written by a takeover itself.
- F-11. **Sidebar.** `sidebar/placement.py` `pin` handles the current lead. For a former lead it returns at most `ungroup`. No command unpins or archives a former lead. `references/sidebar.md` section 5 says that a Coordinator is archived only by `$t3-coordinator-cleanup`. `sidebar/archive.py` has the guards for Workers (idle, settled, listing agrees, no newer run).
- F-12. **Messages in flight.** Messages that were already sent to the former lead (acknowledged outbox items, patrol prompts, Worker or peer replies, `T3_WIP_ATTENTION_V1`, cross-repo handoffs, PR wake-ups) stay in that thread. A turn of the former lead can still be running when `accept` commits: it is the turn that called `prepare`.
- F-13. **Pending receipts of the lead role.** Peer inquiries (`inquiry/`) store the source lead, and `retirement/` can have a running retirement of the old Coordinator (`retirement/ledger.py`). `group close` refuses while a patrol operation is open.
- F-14. **File sizes.** `communication/groups.py` 643 lines, `group_cli.py` 545, `group_commands.py` 652, `group_store.py` 684, `policy/stop_guard.py` more than 700, `scripts/t3-flow.py` 726, `scripts/t3-autonomous-state.sh` 2370. `t3-flow.py` delegates `group` to `communication/group_cli.py`, and `t3-autonomous-state.sh` delegates `patrol-check` to `scripts/t3-autonomous-patrol.py`. New logic belongs in new modules with narrow hooks.
- F-15. **Tests.** Tests set a temporary `HOME` and `T3_AUTONOMOUS_STATE_DIR`. `tests/test_observation_isolation.py` fails for each unclassified test file or class. `tests/patrol_support.py`, `tests/kerrigan_support.py` and `tests/sidebar_support.py` have fixtures for the surrounding systems. `tests/test_install.py` guards the installed file set.
- F-16. **In-flight work.** `feat/heavy-build-gate-and-stale-cancel` owns `policy/test_gate.py` and also edits `t3-branch-dispatcher/SKILL.md`, `tests/test_install.py` and `tests/test_observation_isolation.py`.

## Requirements

- R-1 **Counter.** One durable counter per group counts the turns of the Main Window since the last rotation or reset. A turn counts at most once, however many commands run in it. The design names the counting signal, how it behaves without installed hooks, how a turn is identified, and which turns count. Counting never fails, delays or changes the turn or command that triggers it.
- R-2 **Threshold.** `leadRefreshThreshold` defaults to 20, is a positive integer, and can be configured per group. Invalid values are refused on input. A damaged stored value never breaks the board.
- R-3 **Board.** `group board` shows `leadTurnsSinceRotate`, `leadRefreshThreshold` and `leadRefreshDue` for each group, without a write. A record without the fields reads as 0, 20 and false. Existing keys and values stay.
- R-4 **Reset.** A successful `accept` and an explicit reset set the counter to 0. An explicit `--takeover` is an ownership change too, and the design says what it does to the counter. Cancelled and failed rotations do not reset it.
- R-5 **Reminder.** The coordinator skill adds one brief line in the user's language when the reminder is due. It never blocks work, never repeats in a way that disturbs, never rotates by itself, and is not raised as a decision in Autonomous Mode.
- R-6 **Prepare.** Only the current lead of an active group can prepare, after the user confirmed. The durable record has every field that Locked Decision 2 names. One handoff can be pending per group. The answer has the exact `t3_thread_launch` call. Repeating `prepare` returns the same handoff and the same call. The design says how the workspace strategy and model are determined, what bounds and validates the summary and the URLs, and what makes a handoff expire.
- R-7 **Launch outcome.** The design covers a refused launch, a lost answer, a late thread after a cancel, and two threads from a repeated launch. In every case at most one thread can become the lead, and the user can see which one.
- R-8 **Accept.** `accept` verifies the handoff ID, group, former lead, the identity of the calling thread and that the handoff is still pending, unexpired and unchanged. The design names the evidence that proves that the calling thread is the one that `prepare` launched, and why a forged ID or a foreign thread fails. The transfer is one atomic write. A repeated `accept` by the same thread after success is idempotent and returns the remaining steps. Every refusal writes nothing.
- R-9 **Preserved state.** `groupId`, `groupScopeId`, `epoch`, Dispatcher, model and policy settings, tasks, commands, decisions, notifications, `prPrefix` and thresholds stay byte-equal except for the fields of the transfer. Pending lead outbox items are rebound and delivered.
- R-10 **Cancel.** The current lead can cancel a pending handoff at any time before `accept`, repeatedly. A cancelled handoff can never be accepted. An `accept` and a `cancel` at the same time have exactly one winner.
- R-11 **Old lead after accept.** Each lead command of the former thread is refused, as after a takeover today. A turn of the former lead that is still running cannot change schedules, watches or the group in a way that the new lead does not notice and repair.
- R-12 **Patrol.** With an enabled session the schedule moves to the new lead with the same `sessionId`, audit data, `allowMergeTargets` and `patrolState`. An `idle_paused` session ends with a disabled schedule of the new lead if it is still idle, and wakes up normally when work exists. An active session ends enabled. A failure at any step leaves a state from which `patrol-check` recovers. A plain `--takeover` keeps its present behaviour.
- R-13 **Watched PRs.** The open watched PRs move from the old to the new thread. The design says who supplies the list, how it is checked against the host, in which order unwatch, link and watch happen, and how no wake-up is lost. A failure is visible and repeatable.
- R-14 **Kerrigan.** Items and claims of the group continue with the new lead under the existing rules. The new lead runs `route` before it speaks to the user. No answer of the user is lost or applied twice.
- R-15 **Sidebar and archive.** After `accept`, the new thread is pinned and the old thread is unpinned and archived, automatically. The archive needs proof that the ownership changed, and that the old thread has no running turn or queued message that would be cancelled. If it cannot be archived now, the state is visible and a repeat finishes it. A failed step never changes ownership.
- R-16 **Progress is durable and repeatable.** After an interruption at any point, one command tells the current lead (or the old lead before `accept`) exactly what is left.
- R-17 **Conflicts with other flows.** The design says what `prepare` and `accept` do with a running Coordinator retirement, a closed group, a Dispatcher rotation, an open patrol operation, a `--takeover` or `group close` while a handoff is pending, and a new thread that already has a role.
- R-18 **Compatibility.** Group and session records without the new fields work without a migration. An older plugin version that reads a record with the new fields keeps working. No public schema, receipt or command changes its meaning.
- R-19 **Modularity.** The state machine, token verification and handoff helpers live in `communication/lead_rotate.py`. New production files stay below 500 lines, and the wiring in existing files is thin.
- R-20 **Instructions.** The coordinator skill describes the reminder, the confirmation, `prepare`, the launch, `accept`, the follow-up steps, `cancel` and recovery, in the same style as the existing sections. `references/communication.md`, `references/sidebar.md` and `references/autonomous-mode-protocol.md` hold the contracts. The archive rule in `references/sidebar.md` names the new exception.

## Acceptance Criteria

- AC-1 A new group reports 0, 20 and false. After 20 counted turns the board reports `leadRefreshDue: true`. Several commands in one turn count once. A configured threshold is used. A legacy record reads as 0, 20, false, and reading it leaves the file byte-identical.
- AC-2 `accept` and an explicit reset set the counter to 0. `prepare` and `cancel` do not.
- AC-3 After `prepare` the old lead still leads and can run every lead command. A repeated `prepare` returns the same `handoffId`, `launchClientRequestId` and launch call.
- AC-4 `accept` by the launched thread transfers ownership once. The record differs only in the fields of the transfer. Pending lead deliveries point to the new thread and are delivered.
- AC-5 `accept` is refused without a write for an unknown, changed, cancelled, expired or already used handoff, another group, another former lead, a thread that `prepare` did not launch, a thread with another role, and the Kerrigan hub.
- AC-6 After a failed launch the old lead retries with the same request ID or cancels. After `cancel`, a late thread cannot accept. Of two threads from a repeated launch at most one accepts.
- AC-7 A concurrent `accept` and `cancel`, and two concurrent `accept` calls, have exactly one winner and leave a valid record.
- AC-8 An active session keeps `sessionId`, decisions, patrol history and `allowMergeTargets`, and ends with one enabled schedule bound to the new thread. An `idle_paused` session ends with one disabled schedule bound to the new thread and `PATROL_STATE=idle_paused`. With open work it ends enabled. After an interruption at each step `patrol-check` finishes the migration without a second schedule.
- AC-9 The follow-up steps name each open watched PR once for unwatch and once for link and watch. A PR that was merged or closed meanwhile causes no error. A repeat after success has no steps left.
- AC-10 Open Kerrigan items and claims of the group are answered by the new lead. Without a hub nothing is read or written.
- AC-11 The archive of the old thread is offered only after `accept` and only when it is idle. It is never offered for the current lead or after a cancel. A busy old thread gives a visible, repeatable remainder.
- AC-12 `group close`, `--takeover`, a Dispatcher rotation and a Coordinator retirement with a pending handoff behave as the design says, and none leaves an acceptable stale handoff.
- AC-13 New tests are classified in the metrics isolation guard. CE-5 suites pass.

## Business Behaviour Map

| Behaviour | Kind | Owner | Coverage |
| --- | --- | --- | --- |
| Reminder after 20 lead turns | new | counter module, coordinator skill | AC-1, AC-2 |
| Dispatcher refresh after 12 operations | retained | `communication/group_commands.py` | existing suites |
| Lead change by `bootstrap --takeover` | retained | `communication/groups.py` | existing suites, AC-12 |
| Lead change by a confirmed handoff | new | `communication/lead_rotate.py` | AC-3 to AC-7 |
| Patrol takeover that ends enabled | retained for `--takeover`, changed for a rotation of an `idle_paused` session | `autonomous/patrol.py` | AC-8 |
| Watch of a PR ends with the old thread | new | coordinator skill, follow-up steps | AC-9 |
| Coordinator archived only by retirement | changed: also after an accepted rotation | `sidebar/`, `references/sidebar.md` | AC-11 |

No UI is removed, so there is no list of obsolete UI tests.

## Open Questions

None for the user. The design settles the counting signal, the proof of the launched thread's identity, the expiry rule, the storage of the follow-up progress, and the conflict rules of R-17.
