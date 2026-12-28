# Legacy Single-Thread Coordinator Reference (On-Demand Only)

Read this file **ONLY** when operating in **`non-shared-legacy`** mode (`I-3`, `I-15`) — i.e., draining an already-registered `version: 1` task record owned by the current thread on `<TARGET_BRANCH>`, or running in an environment where Main Window and Dispatcher cannot share the same canonical Git common directory. Never use this path to start a new grouped task when an active Project Group already governs `<TARGET_BRANCH>`.

## Legacy Dispatch (`t3_thread_launch`)

> **Sidebar**: this mode launches Workers from the Coordinator. On entry run `pin`, before each launch run `stage`, and after the launch is recorded run `place` for the Worker and `pin` for this thread, all without `--group`, per [sidebar.md](sidebar.md) section 3. These calls are best effort.

1. For legacy local `v1` three-stage or Standard tasks, follow [communication.md](communication.md) (legacy `prepare -> launch -> bind -> consume` without `--group` flags). Keep `COORDINATOR_THREAD_ID` as `--coordinator` and resolve a fresh `HOST` batch via `panel.py batch` with `--roles HOST` (omitting `--group`).
2. For Small Direct, existing unbound tasks, or non-shared environments, keep a unique `clientRequestId` (reused on transport error) and use only the applicable legacy card from [coordinator-templates.md](coordinator-templates.md) Section B. Never switch transport mid-request.
3. Workspace strategy:
   - Default `worktree`: `{ "type": "worktree", "baseRef": "<BASE_REF>", "branch": "<task-branch>", "startFromOrigin": true|false }`.
   - Override `existing_worktree` / `root`: inspect & pass `EXPECTED_WORKSPACE_PATH`, `EXPECTED_BRANCH`, `EXPECTED_BASE_SHA`, `PREEXISTING_DIRTY_STATE`.
4. After `t3_thread_launch`, record `threadId` + verbatim `link`, call `t3_thread_read` once (bounded), bind the observed worktree, thread, run, and launch `modelSelection` on `v1` protocol tasks, and update the ledger (`Title | Branch | Link | Stage | Status`). Keep all inter-agent launch cards, handoffs, and receipts in English; only the coordinator communicates with the user in the user's language.

## Machine-Wide Slots

A `version: 1` task uses the same [machine-wide cap](wip-cap.md) as a grouped one.

1. If `prepare` answers `queued_for_wip_slot`, nothing was recorded or sent. Execute `recovery.hostCall` and `recovery.armCommand` if they are there, or run `t3-flow.py wip arm --unavailable` once without schedule tools and ignore later calls. Keep your inputs, tell the user the position and end the turn.
2. On `T3_WIP_WAKE_V1` with this thread as `coordinator`, run `status`, then repeat the same `prepare` command with the same inputs. No new option is needed. Resolve a fresh `HOST` batch only if the old one is no longer valid: the place is kept. An unused offer ends after 10 minutes, and the ticket stays in the queue.
3. On `T3_WIP_ATTENTION_V1` with this thread as `coordinator`, do the same for a ticket. For `receipt_unconsumed`, `consume` the result of the finished run.
4. When the user cancels a queued task, run `t3-flow.py wip drop --ticket ID`. Otherwise the ticket gets offers for ever.
5. Deliver every `wip.wakes` item of an answer: `hostCall`, then `ackCommand`.
6. A direct task of a Project Group runs `group prepare-direct` before each send. That is the Dispatcher's work, never this thread's.

A raw `non-shared-legacy` card has no shared record, so it is neither refused nor counted. Start one only when no managed route fits, and tell the user that it runs beside the cap.

## Legacy Stage Handoffs & Wrap-Up

1. Retain the same Host context by default; pass `--fresh-context` only for capacity pressure, lost constraints, or recovery after reconciling state.
2. Inspect returning task sessions via bounded `t3_thread_read`. For `v1` protocol tasks, `consume` the bound result first (`delivered` for Standard final `task.completed`; `ready` for Stage 1→2 / 2→3).
3. Before each stage handoff, verify child is idle, resolve a fresh `HOST` batch with `--workflow "$STATE_FILE"`, read `t3_thread_configure`, configure only if provider/model/effort changed, verify readback, and supply `--selection` to `prepare`.
4. **Stage 1 → Stage 2**:
   - **Case A (`implementationAuthorized == true`, `READY=1`)**: verify `taskDir`/`planDocRef`, `PLAN_COMMIT_SHA`, clean tree, `READY=1`; send prepared Stage 2 command (or Section B2 for unbound legacy) via `t3_thread_send(mode: "queue")`.
   - **Case B (planning-only pause → later approval)**: use `prepare --stage 1 --approve-plan` (or Section C1 for unbound legacy) and require `READY=1` before any Stage 2 handoff.
5. **Stage 2 → Stage 3**: verify `IMPLEMENTED_SHA`, `planCalibration.status` (`passed` or `passed-with-notes`; STOP if `blocked-replan-required`), clean tree, `check-stage-ready --for stage3` (`READY=1`); send prepared Stage 3 command (or Section B3).
6. **Wrap-up / `settle` & serialized `.trellis` push**: follow [coordinator-templates.md](coordinator-templates.md) Sections C2–C3. Never auto-cleanup immediately after PR creation.
