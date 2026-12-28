# PRD: Machine-Wide & Project-Group Active Coding WIP Cap Scheduler

Target branch: `main`. Baseline: `d2934cbc3d3c01ffb4cce32a377182926073d352`. Workflow tier: full TDD. CR tier: high-risk. Implementation and publishing are authorized.

The sections from "Summary" through "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Design and implement a machine-wide and project-group active coding WIP cap scheduler in t3-workflow so concurrent tasks across multiple groups and repositories on the same host do not stampede limited local build slots.

## Goal & User Scenario
On a single developer Mac with 3 local xcodebuild slots, running 10+ concurrent coding/verifying workers across multiple release streams and repositories caused ~60 hours of lock wait, 85-90 minute build lock timeouts, 574GB concurrent DerivedData bloat, and cascading origin/main rebases. Yoyo needs a machine-wide active coding WIP cap integrated cleanly into the Project Group Dispatcher lifecycle.

## Locked Decisions
1. Default Machine-Wide Active Coding WIP Cap = 3 (Configurable):
   - Default active coding/verifying worker cap across the machine is `3` (matching typical 3 local build slots).
   - Configurable via `strategy.json` (`maxActiveCodingWorkers`) at global or project scope (with strict validation, fail-closed symlink protection, and `0` or explicit disable option to turn off capping if desired).
2. Stage 1 Read-Only Planning Is Exempt from the Coding WIP Cap:
   - Only active coding, building, testing, and code-review/verification execution stages (Stage 2, Stage 3, `single-track` / Standard, and `small-direct`) consume a coding WIP slot.
   - Excess tasks may still launch and run Stage 1 read-only planning concurrently. When a task transitions into Stage 2/3 or launches directly into a coding tier while all slots are occupied, it enters an explicit queued state (e.g. `queued_for_wip_slot`) in the Dispatcher/group state and automatically resumes FIFO when a slot frees up.
3. Automatic Slot Release on `decision.required` Pause:
   - When an active coding/verifying task pauses on `decision.required` awaiting human input, it automatically releases its machine coding WIP slot so waiting on a human never starves other ready workers.
   - Once the user resolves the decision, the task re-acquires a slot (immediately if available, or queued FIFO if at capacity) before resuming execution.
4. Machine-Wide Cross-Group & Cross-Repo Lease Registry with Safe Stale Recovery:
   - Store machine-wide active coding slot leases in private 0700/0600 files under `~/.config/t3-workflow/` (outside git repos, symlink-safe, atomic flock locking respecting the documented global lock hierarchy so deadlocks are impossible).
   - Support safe recovery/reclamation of stale or orphaned leases (e.g. crashed/settled/retired workers or expired heartbeats) without ever evicting a live active worker, and surface active slot holders + queued tasks clearly in `group board --json` and CLI inspection/diagnostics.

## Non-Goals
- Do NOT implement heavy/Release 4-config build gating or automatic cancellation of superseded queued build subprocesses (deferred to a separate follow-up task).
- Do NOT build new web/desktop UI controls in model-settings or native bridge panels (CLI/preferences/board JSON visibility only).
- Do NOT add cross-machine/network synchronization.
- Do NOT disrupt or forcibly terminate already-running legacy workers that predate this feature (graceful backward compatibility).
- Do NOT touch files owned by in-flight yoyo-native-ui-bridge or cr-test-only-p3-and-tiered-testing.

## Remaining Assumptions
- Keep new production modules cleanly structured (each production file targeting <= 500 lines) and integrate with existing `t3-flow.py` / `communication/` / `policy/preferences.py` contracts without breaking existing schemas or lock ordering.
- Classify any new test files in the metrics isolation guard (PR #53).
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Required Completion Evidence

- CE-1: New Red-to-Green unit and integration tests proving machine-wide cap enforcement across multiple project groups and repositories (4th concurrent coding task queues FIFO and wakes automatically when an earlier slot releases)
- CE-2: New Red-to-Green tests proving Stage 1 read-only planning is exempt from the cap while Stage 2/3, single-track, and small-direct launches/transitions enforce it
- CE-3: New Red-to-Green tests proving automatic slot release on decision.required pause and re-acquisition (immediate or FIFO queued) upon task.resolve / plan.approve
- CE-4: New Red-to-Green tests proving lock-order safety, symlink fail-closed checks, configuration override via preferences (including disable=0), stale/crashed lease reclamation without evicting active workers, and board visibility
- CE-5: Existing t3-workflow regression suites (test_groups, test_project_groups, test_preferences, test_standing_groups, isolation guard, and install-skills.sh --check) pass cleanly on FINAL_SHA
- CE-6: Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 code review loop (tier=high-risk) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

## Verified Codebase Facts

All paths are relative to `plugins/t3-workflow/` at the baseline. Designers must verify what they build on.

- F-1. **No daemon.** All state lives in files. `scripts/t3-flow.py` and its modules are short-lived processes that agents run. No script can observe whether a T3 thread is alive. Only an agent can, through host tools such as `t3_thread_read`, and it passes the observation in as a file or flag. Nothing emits worker heartbeats today.
- F-2. **Who starts coding runs.** For `local-v2` tasks the Dispatcher of a group runs `t3-flow.py prepare` (returns the exact host payload), makes the host call `t3_thread_launch` or `t3_thread_send`, then runs `t3-flow.py bind` with the observed run, and later `t3-flow.py consume` for a finished run. `prepare` has these forms: launch (`task.start`, stage 1), silent stage advance to 2 or 3 (`stage.resume`, without a command), `stage.advance` with a command, `--approve-plan` (`decision.resolved`, stage 1), `--resolution` (`decision.resolved`, any held stage, for `task.resolve` and `task.steer`), and `--retry` (transport retry of an unbound request that must return a byte-identical payload).
- F-3. **Stage numbers do not say what a run does.** A `tdd` task plans in stage 1 and codes in stages 2 and 3. A `small-direct` task (`record.direct`) and a Standard task (`single-track` with `standard` in the flow record) do all their work in the run that `task.start` launches, with stage 1 in the command. A `single-track` task can also exist without `standard`. See `communication/delivery.py`, `communication/state.py` and `policy/dispatch.py`.
- F-4. **Four transport modes** (`communication/group_store.py`): `local-v2`; `local-direct-legacy`, where the Dispatcher launches from a card and records it with `group task-state`, without a flow record; `remote-legacy`, where the Worker runs on a linked machine or in another repository of this machine (`crossrepo/`, `references/cross-repo.md`), recorded with `group remote-state` and driven by `scripts/t3-cross-repo.py worker-launch` and `worker-send`; `non-shared-legacy`, which is handled in `references/legacy-coordinator.md`. Ungrouped `version: 1` flow tasks also still exist.
- F-5. **Locks.** `LOCK_RANKS` and `lock_rank_guard` in `communication/group_store.py` enforce `workflow_state -> project_enable -> autonomous_session -> repo_groups -> group -> task -> standing_rules -> leaf receipts`. Grouped flow writes take the group lock shared and then the task lock exclusive (`scripts/t3-flow.py`, `_run_fenced_flow`), so the group record cannot be written there. Group and flow locks are per Git common directory. Host calls and other IPC run outside all locks. The state file of the Kerrigan hub (`kerrigan/store.py`) is an existing machine-wide store under `~/.config/t3-workflow/` with a leaf lock.
- F-6. **End of a run.** `delivery.consume` and `communication/reconcile.py` share `apply_event_transition` for `stage.completed`, `task.completed`, `decision.required`, `blocked` and `failed`. A Worker writes its result sidecar and wakes its Dispatcher before its run is terminal. The Dispatcher consumes only a terminal, idle run. A user can also continue a Worker directly (`result --human-direct`, `group reconcile`) without any `prepare`. Tasks also end through `group settle-cleanup`, `group close --force`, a rejected launch, and `retirement/` (`$t3-coordinator-cleanup`).
- F-7. **Waking another Dispatcher.** `communication/transport.py` delivers messages through an idempotent transport when the environment has one. Otherwise it returns a `hostCall` fallback that the calling agent makes itself, followed by an `ackCommand`. Group outbox items belong to one group record in one repository, have an owner role, an epoch and a target thread. A Dispatcher that is idle settles its thread, and a message wakes it. Dispatchers recover from disk on each wake-up, and `group watchdog` and the hourly autonomous patrol are the only periodic checks.
- F-8. **Preferences.** `policy/preferences.py` stores `strategy.json` with the layers global, project, thread and task, tolerates unknown layer keys, validates known ones strictly, and refuses symlinks. `scripts/t3-policy.py preferences` prints the effective layer. `scripts/t3-flow.py` reads it for a launch. The web panel saves through `save_preferences`, which must keep keys that it does not edit.
- F-9. **Board.** `group board --json` is strictly read-only, creates no file or lock, and must work for a repository without any lease store. `group watchdog` and `communication/drift.py` are also read-only.
- F-10. **In-flight work.** `feat/yoyo-native-ui-bridge` owns `nativebridge/`, `scripts/t3-native-bridge.py`, `references/native-ui-bridge.md` and its own tests, and also carries small edits in shared files, among them `policy/preferences.py` (`save_preferences` gets the parameters `wait` and `start`), `references/communication.md`, `standing/store.py`, `sidebar/records.py`, `scripts/install-skills.sh`, `docs/agent-architecture.md`, the plugin READMEs, `CLAUDE.md`, the coordinator skill and `tests/test_observation_isolation.py`. `feat/cr-test-only-p3-and-tiered-testing` has no commits yet and concerns `plugins/t3-cr-loop/` and test tiers. The locked brief names `policy/preferences.py`, the board and the isolation guard as integration points of this task. Edits to such shared files must therefore stay small and additive, and must merge with those edits. Files that only these two tasks own must not change.
- F-11. **File sizes.** `communication/group_commands.py`, `group_receipts.py`, `group_store.py`, `groups.py`, `group_cli.py`, `reconcile.py` and `scripts/t3-flow.py` already exceed 500 lines. New logic belongs in new modules with narrow hooks.
- F-12. **Test isolation.** Tests set a temporary `HOME`. `tests/test_observation_isolation.py` fails for each test class that is not classified. A machine-wide store must follow `HOME` so that no test touches the real registry, and existing suites that start more than three coding tasks under one `HOME` must keep passing without a weakened assertion.

## Requirements

- R-1 **Cap.** At most N coding runs that this feature admitted are active on this machine, across all repositories and groups of the OS account. N is `maxActiveCodingWorkers`, default 3. The check and the reservation are one atomic step, so concurrent Dispatchers can never exceed N.
- R-2 **What counts.** A slot is needed exactly for a run that codes, builds, tests or reviews on this machine: stages 2 and 3 of a `tdd` task, every run of a Standard or other `single-track` task that is allowed to implement, every `small-direct` run, and the local forms of `local-direct-legacy` and of a direct dispatch into another repository of this machine. Read-only stage 1 planning of a `tdd` task never needs a slot, including its planning decisions and plan approval. Runs on a linked machine use no local slot. The design states the rule for each transport mode, for ungrouped `version: 1` tasks and for cleanup runs, and names any mode that it cannot enforce.
- R-3 **Queue.** Without a free slot, the transition is refused before any host payload is returned and before any flow record changes. The task gets the explicit state `queued_for_wip_slot` and one place in a machine-wide FIFO order. Repeating the request keeps the place. A queued task loses no authorization, decision, command or stage, and its command can be claimed and executed later under a newer Dispatcher epoch.
- R-4 **Wake.** When a slot becomes free, the first eligible queued task is resumed without user action, also when its group is in another repository. A lost message, a crashed releaser, a dead or rotated Dispatcher, a closed group and a disabled auto-delivery must not lose the wake-up for good or block the tasks behind it forever. The design names the recovery path for each.
- R-5 **Release.** A slot is released when the run that holds it has ended and the task does not continue at once: on `decision.required`, `blocked`, `failed`, `task.completed`, settlement, retirement and forced close. After `decision.required` the resumed task acquires a slot again before its next run, at once or through the queue. The design settles the handover from stage 2 to stage 3 explicitly.
- R-6 **Crash safety.** Acquisition, flow record, host call, binding, consumption and release are separate steps. An interruption between any two of them leaves neither a permanent phantom slot nor a run without a slot that later exceeds the cap unnoticed. A transport retry (`--retry`) of an admitted request keeps its slot, never needs a second one, and returns the identical payload.
- R-7 **Reclamation.** A lease is reclaimed only with positive evidence that its run cannot be active: records that prove the end of the run or task, or a host observation that an agent supplies. Elapsed time alone is never proof and at most marks a lease as suspect. Unreadable, missing or contradictory evidence keeps the lease and is shown. A live Worker is never evicted, interrupted or messaged.
- R-8 **Configuration.** `maxActiveCodingWorkers` is valid only in the global and project layers and is an integer in a documented range. `0` disables capping. Invalid values and unsafe paths fail closed with a clear error. The design defines what a project value means next to the machine-wide value, and guarantees that a value of one project cannot starve or overrun the other projects unnoticed. Changes apply to the next decision without a restart. Lowering the cap never stops a running Worker. A CLI command sets and clears the value. There is no new UI control, and saves from the existing panel keep the value.
- R-9 **Storage.** The registry lives in private files (directory 0700, files 0600, same owner) under `~/.config/t3-workflow/`, refuses symlinks at the directory, file and lock, writes atomically, and has a version. A damaged registry fails closed for new coding runs, is never overwritten silently, and has a documented recovery. Its lock has a fixed place in the global lock order and is never held during a host call, a Git command or another process.
- R-10 **Visibility.** `group board --json` shows the machine-wide cap, slot holders and queue with positions, and marks the queued state on the tasks of the group. A CLI command shows the same with diagnostics and suspect leases, without a group. Both are read-only. Output names repository, group, task, stage and thread, and no secrets.
- R-11 **Compatibility.** Tasks that run when the feature is installed are not stopped, not refused at `bind` or `consume`, and not counted as violations. They enter the cap at their next coding transition. Records without lease fields stay valid. Older plugin versions that run on the same machine do not break the registry, and the resulting limit of the guarantee is documented. Existing command, event and result schemas and the lock order stay valid.
- R-12 **Dispatcher contract.** The skill text of `t3-branch-dispatcher` and the reference documents tell the Dispatcher what to do on a queued answer, on a slot wake-up, when it releases a slot for another group, and when it finds a suspect lease. English and Chinese user documentation and the ADRs stay in sync with the behavior.

## Acceptance Criteria

- AC-1 (CE-1): with three active coding runs in at least two repositories and groups, a fourth is queued without a payload or flow change, a fifth queues behind it, and each release resumes exactly the first one through a real wake-up record or call for the right Dispatcher.
- AC-2: parallel processes that compete for the last slot never exceed the cap and keep a strict order.
- AC-3 (CE-2): stage 1 planning of `tdd` tasks starts and resumes while all slots are occupied. Stage 2, stage 3, Standard, `single-track` and `small-direct` transitions are admitted or queued by the cap.
- AC-4 (CE-3): consuming `decision.required` of a coding run frees its slot. `task.resolve` and `plan.approve` continue correctly, at once or from the queue, and the decision stays open until the resumed run is really dispatched.
- AC-5: crash tests at each step boundary of R-6 end in a correct count after recovery. `--retry` returns the identical payload with one lease.
- AC-6 (CE-4): settled, completed, retired and closed tasks lose their leases. A lease with a running, unknown or unreadable Worker survives any elapsed time.
- AC-7 (CE-4): lock-order, permission, symlink and damaged-file tests fail closed. The default, global, project, invalid and `0` configurations behave as documented.
- AC-8 (CE-4): board and CLI show holders and queue correctly and create no files.
- AC-9: tasks and records from before the feature continue without a refusal.
- AC-10 (CE-5): the existing suites pass without weakened assertions, and all new test classes are classified in the isolation guard.
- AC-11 (CE-6): per-ID Red-to-Green proof, calibration, review and PR evidence as required by the workflow.

## Business Behavior Map

| Behavior | Kind | Owner | Coverage |
| --- | --- | --- | --- |
| Start or resume a coding run while a slot is free | retained, with a lease | Dispatcher, `t3-flow.py prepare` | existing flow and group suites, AC-3 |
| Start or resume a coding run while all slots are used | changed: queued instead of started | new lease module | AC-1, AC-2 |
| Stage 1 planning, plan approval, planning decisions | retained | `t3-flow.py` | existing suites, AC-3 |
| Pause, resolve and continue | changed: slot is released and acquired again | consume, reconcile, prepare | AC-4 |
| Transport retry, duplicate consume, rotation, takeover | retained | delivery, group commands | existing suites, AC-5 |
| Cleanup, settlement, retirement, forced close | retained, and they end the lease or queue place | receipts, retirement, groups | AC-6 |
| Board, watchdog and drift output | retained, with added fields | groups, drift | existing suites, AC-8 |
| Strategy preferences | retained, with one new key | `policy/preferences.py` | existing suites, AC-7 |

Nothing is retired.

## Open Technical Questions For The Design

These are engineering choices, not product questions: where the acquire and release hooks sit, how the queue hands a slot to a Dispatcher in another repository, how a reservation of an unresponsive Dispatcher is passed on without breaking FIFO for responsive ones, how a project value combines with the machine-wide value, the stage 2 to 3 handover, the enforcement point for `local-direct-legacy` and local cross-repository dispatch, and the lock rank of the registry.
