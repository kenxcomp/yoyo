# PRD: Autonomous Mode Idle Auto-Pause and Activity Auto-Resume

Target branch: `main`. Baseline: `72cdf6d9aad90fea6fb53febb08e425a3f22fdbc`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections "Goal", "Problem & User Scenario", "Locked Decisions", "Non-Goals" and "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Goal

Implement Autonomous Mode Idle Auto-Pause & Activity Auto-Resume (`autonomous-idle-quiet`, PR-1 of the Coordinator context-hygiene initiative) so an active grouped Autonomous session stops injecting hourly patrol prompts into the Coordinator Main Window when the Project Group is completely idle, and automatically resumes hourly patrols as soon as new work enters the group.

## Problem & User Scenario

Today, when Autonomous Mode (`ACTIVE=1`) is enabled for a Project Group, the 1-hour `schedule_task` (with `bindToCurrentThread: true`) injects a full patrol prompt and assistant turn into the Coordinator Main Window every single hour even when the group has zero open tasks, zero pending decisions, zero open commands, zero pending deliveries, and zero open PRs. Over an idle night or weekend, empty patrols severely bloat the Coordinator thread's context window.
T3 Code's native `schedule_task` tool supports updating an existing `scheduledTaskId` in place with `enabled: false` (pause without deleting) and `enabled: true` (resume).

## Locked Decisions

1. Complete Silent Pause When Fully Idle (`enabled=false`, Zero Main-Window Injections):
   - Define a strict, fail-safe idle predicate for a grouped Autonomous session (`ACTIVE=1`): the group is idle ONLY when ALL of the following are zero/empty: open tasks, open/pending decisions, open commands, pending deliveries, AND linked open PRs.
   - If ANY single dimension is non-zero (e.g., an open PR awaiting Codex review/merge, a queued WIP-capped task, a pending delivery, or an open decision), MUST NOT pause.
   - When a patrol (or post-settle idle check) confirms full idleness: record a local idle heartbeat and transition session patrol state to `idle_paused` (preserving `ACTIVE=1`, `sessionId`, `scheduledTaskId`, and audit history) and emit/execute `schedule_task(scheduledTaskId=..., enabled=false)` (with ACP fallback support) so zero further turns are injected while idle.
2. Automatic Activity Resume (`enabled=true`):
   - When new active work enters the Project Group while `ACTIVE=1` and `patrolState == idle_paused` (e.g., `group submit` admitting a new `task.launch` or other active command, or an explicit patrol/wake/status check observing non-idle work), expose a clear machine-readable resume hint/hostCall (e.g., `schedule_task(scheduledTaskId=..., enabled=true)`) and transition `patrolState` back to `active` once confirmed/applied.
   - Also handle the failure/recovery edge case cleanly: if `schedule_task(enabled=false)` or `enabled=true` fails or `scheduledTaskId` is missing/not-found, degrade safely without corrupting the autonomous session state or leaving `idle_paused` stuck when active work exists.
3. Full Backward Compatibility with Disable, Audit Report & Panel:
   - `/t3-autonomous-mode off` (`disable`) MUST work cleanly whether `patrolState` is `active` or `idle_paused` (still deleting `SCHEDULED_TASK_ID` via `delete_scheduled_task`, recording `SCHEDULE_CLEANUP_STATUS`, generating `.md` and `.html` audit reports cleanly without leaving orphan scheduled tasks).
   - Existing autonomous session JSON files that predate `patrolState` MUST load seamlessly (defaulting to `active`).
   - Audit panel (`t3-autonomous-panel.py`) and `status`/`show` output MUST surface `PATROL_STATE=active|idle_paused` cleanly.
4. Clean Modular Implementation & Doc Sync:
   - `plugins/t3-workflow/scripts/t3-autonomous-state.sh` is already ~2,370 lines. Place the new idle-state evaluation, state-transition, and schedule pause/resume helper logic in a dedicated cohesive Python module (or clean helper under `plugins/t3-workflow/autonomous/` or `plugins/t3-workflow/communication/`) with thin CLI wiring in `t3-autonomous-state.sh` and `t3-flow.py` — do NOT bloat `t3-autonomous-state.sh` with large inline code.
   - Sync `plugins/t3-workflow/skills/t3-autonomous-mode/SKILL.md`, `plugins/t3-workflow/references/autonomous-mode-protocol.md`, and `plugins/t3-workflow/skills/t3-branch-coordinator/SKILL.md` cleanly.

## Non-Goals

- Do NOT implement Coordinator turn-count reminders (`leadRefreshDue`) or one-click Lead Rotation (`lead rotate` / automatic handoff) in this PR — that is queued separately as PR-2 (`coordinator-lead-rotate`).
- Do NOT change risk evaluation rules, decision audit logging (`availableOptions[]`), standing auto-approve rules, or PR merge gates.
- Do NOT change the machine-wide coding Worker WIP cap (PR #57) or `test_gate.py` (in-flight Task C).

## Remaining Assumptions

- Classify any new test files in the metrics isolation guard (PR #53).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Required Completion Evidence

- CE-1: New Red-to-Green unit and integration tests proving that a grouped autonomous session transitions to idle_paused and emits/executes schedule_task(enabled=false) ONLY when open tasks, open decisions, open commands, pending deliveries, and open PRs are all zero
- CE-2: New Red-to-Green tests proving non-zero work in any single dimension prevents pausing, and new activity (e.g. task.launch or active command/PR) triggers automatic resume back to active with schedule_task(enabled=true)
- CE-3: New Red-to-Green tests proving disable/audit-report/panel and legacy session JSON files without patrolState work cleanly with zero orphan scheduled tasks and safe degradation if schedule_task fails
- CE-4: New idle-quiet logic cleanly isolated in a dedicated helper module (not bloating t3-autonomous-state.sh), with SKILL.md and autonomous-mode-protocol.md synced
- CE-5: Existing regression suites (test-t3-autonomous-state.sh, affected t3-workflow tests, metrics isolation guard, replay verify-baseline, and install-skills.sh --check) pass cleanly on FINAL_SHA
- CE-6: Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=standard) converged cleanly, and GitHub PR opened against main with verified head == VERIFIED_SHA

## Verified Codebase Facts

Paths are relative to `plugins/t3-workflow/` at the baseline. Designers must verify what they build on.

- F-1. **Scripts cannot call the host.** Only an agent can call `schedule_task`, `pull_request_read` or `t3_thread_send`. Scripts return a machine-readable `hostCall` (`{"tool", "args"}`) and a follow-up command that records the result. Existing examples: `communication/group_outbox.py` (`hostCall`, `ackOutboxId`) and `wip/delivery.py` (`hostCall` for `schedule_task`, `armCommand`, `ackCommand`). Every state change that depends on the host is therefore at least two steps, and an agent can stop between them.
- F-2. **Host tool contract.** `schedule_task` with `scheduledTaskId` updates only the given fields of that task. `enabled: false` pauses it. `list_scheduled_tasks` takes an optional `scheduledTaskId`. `delete_scheduled_task` deletes. The host is the only authority on whether the schedule is really paused. When the native tools are absent, the agent uses `acp-mcp-call` (`references/autonomous-mode-protocol.md` section 3A).
- F-3. **Session record.** `scripts/t3-autonomous-state.sh` owns `<state dir>/<project key>/groups/<groupId>-<refDigest8>.json` and its `.lock` (Bash, with inline Perl in `run_auto_perl`). Each write takes `with_session_lock` and replaces the file atomically. Fields and enums are declared in `references/autonomous-state.schema.json` with `additionalProperties: false` at the root and in `schedule`. The loader only checks `schemaVersion == 1`. `disable` writes the archive copy, then the live file, then the Markdown report, and then the offline page through `scripts/t3-autonomous-panel.py`. `bind-schedule` refuses a different `scheduledTaskId` when one is bound.
- F-4. **Who reads the session record.** `status`, `show`, `report`, `enable` (`ALREADY_ACTIVE=1` branch); `communication/group_commands.py` (`permit`, under `autonomous_session -> group`); `communication/watchdog.py` (skips groups with an enabled session, so an idle-paused group gets no watchdog drift report either); `retirement/evidence.py`; `autonomous_audit/sessions.py`, `view.py`, `archive.py`, `panel.py`, `web/app.js`; `scripts/t3-native-bridge.py` consumers through `autonomous_audit`.
- F-5. **Lock order.** `LOCK_RANKS` in `communication/group_store.py`: `workflow_state -> project_enable -> autonomous_session -> repo_groups -> group -> task -> standing_rules -> standard_evidence`. `lock_rank_guard` raises on a violation. `group submit` runs under the group lock, so the session record cannot be locked or written there. It can only be read or written before the group lock is taken or after it is released.
- F-6. **Group dimensions on disk.** `communication/groups.py`: `is_open_task` / `task_is_open` is the single open-task predicate (it overlays the flow record of a `local-v2` task and keeps a task with `pendingGroupConvergence` open). `OPEN_COMMAND_STATUSES` is the open-command set. An open decision has `status == "open"`. `is_pending_outbox` is the pending-delivery predicate. A WIP-queued task is an open task. `board` **paginates tasks** (`page_size` 20, `totalTasks`), runs drift and Kenotex probes, and lists receipts, so one page of a board is no proof that no open task exists.
- F-7. **PRs are not on disk.** Open PRs linked to the group are known only to the host (`list_thread_pull_requests`, `pull_request_list`, `pull_request_read`). A completed `local-v2` task has the closed status `completed` as soon as its PR is published, although the PR is still open. So the disk alone can look idle while a PR waits for review. Published PRs leave traces in flow records (`settledPublications[]`) and `pub-*` receipts.
- F-8. **Session pending decisions.** The session has its own `pendingDecisions[]` (Checklist B, `queue-pending`) with `status` `pending` or `resolved`. No existing command ever sets `resolved`.
- F-9. **Entry points of new work.** `group submit` (`task.launch`, `task.resolve`, `task.steer`, `task.settle`, `pr.merge`, `reconcile.confirm`, `dispatcher.refresh` and others) from the Main Window, also through `group submit --decision` (standing rules) and through the Native UI Bridge; `group notify` from the Dispatcher (decisions, outbox items to the lead); `group reconcile` for human-direct continuations; `bind-dispatcher` and `bootstrap --takeover`. The agent that runs the command is not always the Main Window. The schedule is bound to the Main Window thread, but `schedule_task` with a `scheduledTaskId` is a project-level host call.
- F-10. **Output contracts.** `t3-flow.py group ...` prints one JSON object. `t3-autonomous-state.sh` prints `KEY=value` lines for `status` and JSON for `show`. Optional additional answers are attached as an extra key after the committed result, and a failure of the extra part never fails the command (`wip` key, `Note.attempt` in `wip/delivery.py`).
- F-11. **File sizes.** `scripts/t3-autonomous-state.sh` (2370 lines), `communication/group_cli.py` (545), `groups.py` (643), `group_commands.py` (652), `group_store.py` (684) and `scripts/t3-flow.py` (726) already exceed 500 lines. New logic belongs in new modules with narrow hooks.
- F-12. **Test isolation.** Tests set a temporary `HOME` and `T3_AUTONOMOUS_STATE_DIR`. `tests/test_observation_isolation.py` fails for each test file or class that is not classified. `scripts/test-t3-autonomous-state.sh` validates a generated state file against `references/autonomous-state.schema.json`.
- F-13. **In-flight work.** `feat/heavy-build-gate-and-stale-cancel` owns `policy/test_gate.py`. It has no commits yet.

## Requirements

- R-1 **Idle predicate.** One pure predicate decides idleness from a complete reading of the group. It returns the count or evidence of each of the five dimensions and the reasons that block a pause. Zero in all five dimensions is the only idle result. Unreadable, missing, contradictory, incomplete (paginated), stale or malformed evidence in any dimension means "not idle", with a reason, and never an error that breaks the patrol.
- R-2 **Local dimensions.** Open tasks, decisions, commands and deliveries are read from the authoritative records with the existing predicates (F-6), over all tasks of the group. Pending decisions include the open decisions of the group and the unresolved `pendingDecisions[]` of the session.
- R-3 **PR dimension.** The caller supplies an observation of the linked open PRs that it read from the host for this check. A missing, incomplete or old observation is not idle. The design names the shape, how completeness and freshness are proven, and how the result is cross-checked against the PRs that the group's own records prove as published, so that a caller that forgets a PR does not cause a false pause.
- R-4 **Pause.** Only an enabled grouped session with a bound `scheduledTaskId` whose group is active and which passes the predicate can pause. Pausing records an idle heartbeat in the audit history, returns the exact `schedule_task` host call with `enabled: false`, and ends in `patrolState: "idle_paused"`. `ACTIVE=1`, `sessionId`, `scheduledTaskId`, decisions and patrol history stay. Standalone (ungrouped) sessions never pause and keep their present behaviour.
- R-5 **No lost wake-up.** Work that enters between the idle check, the host call and its confirmation is never left with a paused schedule and without a resume hint. The design states the order of steps and the result of an interruption after each one.
- R-6 **Resume.** While the session is `idle_paused` (or a pause is under way), each command that admits new active work, and each explicit check that sees non-idle work, returns the exact `schedule_task` host call with `enabled: true` and the command that confirms it. The state returns to `active` only after the host call is confirmed. The hint repeats until then. The admission itself never fails or changes because of the hint, and writes no session state while it holds the group lock (F-5).
- R-7 **Failure of the host call.** A failed pause leaves (or returns) the session `active` with patrols running. A failed resume keeps the resume debt visible and retryable. A missing or not-found schedule leads to a documented recovery: a new schedule can be created and bound to the same session, and `idle_paused` never remains when active work exists and the recovery has run. Repeating any step is idempotent. Nothing blind-overwrites a schedule that still exists.
- R-8 **Disable.** `disable` works unchanged from every patrol state, also while a pause or a resume is under way. It still demands the cleanup status of the bound schedule, and deletes by `scheduledTaskId`, which works for a paused task. No pause or resume step can run against a disabled, replaced or mismatched session.
- R-9 **Legacy records.** A session record without the new field behaves as `active` everywhere, with no migration step. Reading it does not write. Existing keys of `status`, `show`, `report`, `enable` and of `t3-flow.py group` answers keep their names, order-independent meaning and values. The new fields are additive and declared in the schema as optional.
- R-10 **Visibility.** `status` and `show` surface `PATROL_STATE=active|idle_paused` for enabled sessions. The Markdown report, the offline page and the live panel show the patrol state and the idle heartbeats in the user's language. An intermediate step, if the design needs one, is shown separately and never as a third value of `PATROL_STATE`.
- R-11 **Modularity.** The predicate, transitions and host-call builders are in a dedicated Python module below 500 lines per file. `t3-autonomous-state.sh`, `t3-flow.py` and `communication/` get thin wiring only. There is one writer discipline for the session record: the same lock file, atomic replacement and file mode as today.
- R-12 **Instructions.** The patrol prompt template, the autonomous-mode skill, its protocol reference and the coordinator skill describe exactly when to run the idle check, how to observe PRs, which host call to execute, how to confirm it, how to react to a resume hint, and the ACP fallback. If a Dispatcher can receive a hint, its skill says what to do with it. Sessions whose schedule still carries the previous prompt text keep working.

## Acceptance Criteria

- AC-1 A grouped enabled session with zero work in all five dimensions returns the pause host call, records one idle heartbeat, and after confirmation reports `ACTIVE=1` and `PATROL_STATE=idle_paused` with the same session, schedule and history.
- AC-2 For each of the five dimensions, and for each kind of missing or damaged evidence, a session that is otherwise idle does not pause, and the answer names the dimension. This includes an open task on a later board page, a WIP-queued task, a session `pendingDecisions[]` entry and a published PR that the observation leaves out.
- AC-3 With `idle_paused`, `group submit` of a `task.launch` and of another active command returns its normal answer plus the resume host call. After confirmation the state is `active`. Without confirmation the next check returns the hint again.
- AC-4 Work that arrives after the idle check and before the confirmation of the pause does not leave the session paused without a resume hint.
- AC-5 Failure or `not-found` of either host call leads to the states that R-7 describes. No step corrupts the record, and repeating it changes nothing further.
- AC-6 `disable` succeeds from `active`, `idle_paused` and any intermediate step, with a correct cleanup receipt, archive, Markdown report and offline page. A later pause or resume step for that session is refused without a write.
- AC-7 Fixtures of older live and archived sessions load as `active` in `status`, `show`, `report`, the panel and the offline page. Reading them leaves the files byte-identical.
- AC-8 Ungrouped sessions, groups without an enabled session and disabled sessions get no new output key from `group submit`, and their behaviour is unchanged.
- AC-9 New tests are classified in the metrics isolation guard. CE-5 suites pass.

## Business Behaviour Map

| Behaviour | Kind | Owner | Coverage |
| --- | --- | --- | --- |
| Hourly patrol while any work exists | retained | patrol prompt, schedule | AC-2 |
| Patrol during full idleness | retired (replaced by the pause) | new module | AC-1 |
| Resume on new work | new | new module, `group submit` answer | AC-3, AC-4 |
| `enable`, `bind-schedule` with a different ID while a schedule is bound | retained: refused; a recovery path for a vanished schedule is new | `t3-autonomous-state.sh` | AC-5 |
| `disable` and closure reports | retained, extended by the patrol state | `t3-autonomous-state.sh`, `autonomous_audit/` | AC-6 |
| `group submit` answer for sessions that are not paused | retained | `communication/group_cli.py` | AC-8 |
| Standalone sessions | retained | `t3-autonomous-state.sh` | AC-8 |

No UI is removed, so there is no list of obsolete UI tests.

## Open Questions

None for the user. The design settles the intermediate step (if any), the shape of the PR observation, which commands besides `group submit` attach the hint, and how an unresolved session `pendingDecisions[]` entry whose blocker has demonstrably ended is treated.
