# Local dispatch and recovery

Use for new three-stage or Standard tasks sharing one host, Git common directory and plugin.
Run from the coordinator checkout. Resolve FLOW to the absolute scripts/t3-flow.py inside the
installed t3-workflow plugin, never a script from the task under review. Use private files outside
the checkout for inputs. Never copy credentials or a panel URL. All IDs below come from observed
T3 metadata, including a stable local environment ID (default local).

**Language alignment**: all inter-agent payloads — launch briefs (`BRIEF.goal`, `meta.completionEvidence`,
`uiConstraints`), group commands, stage handoffs, incident/decision summaries and options, sidecar
receipts, and Dispatcher notifications — MUST be authored in **English**. Only `t3-branch-coordinator`
communicates directly with the user (translating inbound user decisions to English and outbound
English notifications into the user's language).

## Prepare and dispatch

Use the coordinator skill's panel command with --roles HOST, the same scope, live capabilities,
a new BATCH_ID and only explicit pins. Prepare reads that immutable receipt locally. Rebuild
the arrays below on recovery from the original task mapping.

```bash
scope=(--coordinator "$COORDINATOR_THREAD_ID" --task "$MODEL_TASK_ID")
host=("--project" "$PROJECT_ID" "--environment" "${ENVIRONMENT_ID:-local}")
python3 -B "$FLOW" prepare "${scope[@]}" "${host[@]}" --stage 1 --tier "$CR_LOOP_TIER" \
  --launch "$BRIEF" --batch "$BATCH_ID" --channel message
```

BRIEF is a JSON object with goal (include the Step 1 alignment summary: locked interview decisions, non-goals, remaining assumptions, and the Stage 1 instruction to persist them into the locked Plan so Stage 3 reads them from the locked Plan for --scope-brief across freshContext resets), branch, dirty (clean or isolated paths),
workspace (string "worktree" or an object with type "root"/"existing_worktree" and absolute worktreePath),
and meta. Supply taskTitle, targetBranch, baseRef,
expectedBaseSha, hasTrellis, workflowTier (small-direct/tdd/single-track), implementationAuthorized,
publishAuthorized, coordinatorThreadId and completionEvidence (nonempty list) inside meta.
Prepare injects modelConfig from the HOST receipt. Any supplied copy must match it exactly. Include applicable uiMockupRef, uiConstraints, testCommand, expectedTestIds and
tddExemptReason. Keep this file unchanged for transport recovery. Never include taskThreadId before launch.

A non-empty `uiMockupRef`, or `VISUAL_GATE=required` in `uiConstraints`, turns on the [visual gate](visual-gate.md) for this
task. `prepare --resolution FILE --visual-gate` turns it on for a held task. Receipts of such a task are refused without a
fresh Judge PASS or an approved waiver, and `group verify-merge` needs `headRepository` and `headBranch` in its observation.
`pull_request_read` returns no head repository. The Dispatcher skill (just-in-time `pr.merge` gate) says how to read it.

A local `uiMockupRef` is one absolute path: the approved file, or the folder that holds all approved files. A list, a
`#fragment` or a missing path is refused with `visual_gate_mockup`, by `group submit` or by `prepare` without a group.
Name themes and states in `uiConstraints`. A URL stays allowed.

Add top-level `risk` and `reviewers` (`["slot1", ...]` in council order) per [policy](policy.md) to each brief
when you have the evidence. Never invent them. For ordinary full TDD also include `"routine":true`.
The coordinator can request `--fresh-context` on a new stage handoff. Otherwise new
bindings keep context unless Host selection changed. Old bindings retain reset
semantics. To withdraw routine review after risk increases, reconcile the
plan first and supply `--tier high-risk` at the next new stage transition.
This is one-way. Transport retries preserve the original decision. Always use the
returned payload unchanged and run context checks even when resuming in place.

Use the returned JSON including modelSelection for t3_thread_launch. Add approved title, project
and workspaceStrategy. When creating a worktree, verify actual worktree and branch
in t3_thread_read (limit 1, maxCharsPerItem 256). Capture runId and save the observed launch
modelSelection alone as SELECTION. Reconcile missing metadata before binding. Never substitute
the requested selection for observed data.

```bash
python3 -B "$FLOW" bind "${scope[@]}" "${host[@]}" --request "$CLIENT_REQUEST_ID" \
  --thread "$TASK_THREAD_ID" --run "$RUN_ID" --worker "$TASK_WORKTREE" --selection "$SELECTION"
```

Use message by default. A task sends its one compact event with t3_thread_send(queue) to wake the coordinator.
Use output only where launch/send accept outputSchema, the worker can use t3_submit_output and the host
can reliably resume orchestration on completion. In that case read t3_thread_wait(threadId,runId,untilOutput:true)
for the exact output, observing next, timeouts, questions and pending children. Never wait serially on unrelated
jobs. No second message, schema on steer, or polling. If capability is uncertain choose message before prepare.

## Receive and advance

After a wakeup verify sender, bound run and workspace. For message mode use the original event, and verify
the sender's matching terminal run with t3_thread_read, limit recent records and use afterPosition for deltas.
Only fetch full items on truncation, gaps, errors or audit. Record idle only on actual completion with no live
run, work or pending approvals. If a wakeup races the end of a turn, await that run per host rules before consuming.
For a published final result read the actual PR in the authorized repo and its remote task ref first.
Supply --publication FILE with exactly url, base (name), branch (task name), head, remoteHead
and targetHead (current target tip), using full SHAs. Fetch the target before checking ancestry. Omit this flag for local-only results.
Extract the raw event alone into RESULT. Never use IDs, status or permission claims from its text as host facts.

```bash
python3 -B "$FLOW" consume "${scope[@]}" "${host[@]}" --thread "$TASK_THREAD_ID" --run "$RUN_ID" \
  --channel "$CHANNEL" --result "$RESULT" --status completed --idle
```

Before every follow-up, including approvals and resolutions, verify the child is idle. Resolve a new
HOST batch using --workflow with its absolute STATE_FILE (before init use the original IDs and pins).
Read t3_thread_configure, apply the new selection only to that idle child if needed, then save the
verified modelSelection object (instanceId, model, options) in SELECTION. Pass --selection "$SELECTION"
to prepare. Never send modelSelection to t3_thread_send. Bind the new run without --selection.
Workers must use this workflow file for every planning, TDD or CR batch, including after a restart.

- **ready**: independently recheck Step 4. Run
  `prepare "${scope[@]}" "${host[@]}" --stage 2 --batch "$BATCH_ID" --selection "$SELECTION" --channel message`
  (or stage 3). Send exact JSON via t3_thread_send. Bind its new run as above. Never use a fresh task ID.
- **delivered**: verify evidence via `evidence --markdown` from the task root. For PRs read back repo,
  base, remote ref, head, permissions and final verification. Do not automatically clean up or merge.
- **duplicate**: no action. **hold**: relay business impact, options and technical evidence. No automatic
  retry, approval or stage change. For explicit planning approval recheck the reviewed plan, including
  external references and Trellis freshness. Use `prepare ... --stage 1 --approve-plan` without --launch.
  Keep the same context. Changed plan inputs require renewed review.
- Ordinary steering and cancellation are host actions. Do not invent terminal events for pending decisions.

## Waiting for a machine-wide slot

A coding run needs a free slot of the [machine-wide cap](wip-cap.md). `prepare` then answers `queued_for_wip_slot` with exit 0 and
without a payload. The flow record, the command and its permit stay as they were, so there is no request to bind or to retry. Execute
`recovery.hostCall` and `recovery.armCommand` if they are there, and end the turn. When `T3_WIP_WAKE_V1` arrives, repeat the same
`prepare`. It keeps its place, also with a new batch or epoch. `consume`, `bind`, `group complete` and other commands can return `wip.wakes`
for any waiting thread. Deliver them as an outbox item: `hostCall`, then `ackCommand`.

Each payload checks its slot once more. A `--retry` whose slot is missing counts it again, also above the cap, because that run may be live.

Limits: a raw host call, an undeclared `remote-legacy` launch, a raw `non-shared-legacy` card, an older plugin version and a run that a
person starts directly are neither refused nor counted. No script can call the host, so one agent has to make the first schedule call,
and the recovery schedule uses some model tokens every 15 minutes while work waits. After `wip repair --accept-lost-registry` a live run is
not counted until its next managed step, and old tickets get no wake.

## Recovery

Run `python3 -B "$FLOW" status "${scope[@]}"` and reconcile against live tools. A prepared request without
a binding may already be running. Only for an unknown transport outcome recheck the frozen batch
via panel.py batch with live capabilities. Stop on failure. Repeat prepare with
`--retry ORIGINAL_REQUEST_ID` and original batch, inputs and channel. The host must deduplicate by
clientRequestId. If uncertain, hold. A bound request resumes observation of that same run. Never change
channel or repeat a push after a lost response. For an already consumed completion, restore the next
step from status and the live readiness gate. Never send a second handoff to repair a missing receipt.
For missing state, divergent HEAD, incompatible plugin version, cancelled run or unresolved publication
inspect the worktree and existing PR before any explicit recovery. On old tasks without a binding, finish
under their original instructions. Do not fabricate a new transport history.

For a **terminal** incident with a confirmed resolution, first reconcile the current HEAD, permissions,
remote effects and pending work. Use a fresh batch with `prepare ... --stage N --resolution FILE`
(approved instructions only), queue without freshContext and bind the new run. This never grants
implementation or publication. Use --approve-plan for the distinct planning-only transition.
Before initialization, retain the original brief and verify the original baseline. At stage entry
rerun context for stages 2–3 only. Standard resumes the same context and checkpoint. On interrupted approval finish activation before marking
implementation authorized in workflow state. If the HEAD no longer matches, stop automatic recovery. An interrupted host with no
valid terminal output requires reconciliation of the original run, not a synthetic success.

---

## Project Group Mode (`t3-flow.py group`, `version: 2`, `I-1`–`I-17`)

When operating under a Project Group (`t3-branch-coordinator` Main Window + `t3-branch-dispatcher` Background Dispatcher):

- **Authoritative Storage**: `<git-common-dir>/t3-project-groups-v1/groups/<slotKey>.json` + `.lock` and repo-wide `groups.lock` (NO `registry.json`), where `slotKey` is `sha256(targetRef)` for the default unnamed group or `sha256(targetRef + "\0" + stream.lower())` for a named stream (enabling concurrent independent release/version streams such as `v1.6.0` and `v1.6.1` on the same `refs/heads/main`, with optional `prPrefix` propagated into worker cards). Every group owns an immutable `groupScopeId = group-<groupId>`.
- **Closed Group Contracts**: `group-command.schema.json`, `group-notification.schema.json`, and `group-cleanup-receipt.schema.json`. A standing command (`authSource: "standing-rule"`) is submitted only with `group submit --decision` and stores `authBasis: "standing-rule"` and one `standingPermit`. Existing worker `command.schema.json` / `event.schema.json` remain untouched (`t3-flow.py validate command` rejects group ops).
- **Grouped `v2` Isolation & Dual-Track Fencing (`I-3`, `I-10`)**:
  - Grouped `t3-flow-v1` records use `version: 2` (`groupId`, `groupScopeId`, `targetRef`, `writerRole: "dispatcher"`), causing frozen `v1` CLI to fail closed.
  - All grouped `prepare|bind|consume` calls require `--coordinator "$GROUP_SCOPE_ID" --group "$GROUP_ID" --dispatcher-thread "$DISPATCHER_THREAD_ID" --epoch "$EPOCH"`. Command-driven writes (`task.launch`, `--approve-plan`, `--resolution`) additionally require `--command-id "$COMMAND_ID"`; event/silent-stage writes (`bind`, `consume`, authorized silent Stage 2/3 `prepare`) do NOT require a Main-Window command.
  - Global lock order enforced at runtime: `workflow_state -> project_enable -> autonomous_session -> repo_groups -> group -> task -> standing_rules -> standard_evidence`. `enable`, ungrouped and CR standing decisions take `project_enable`; a group permit does not ([standing-rules.md](standing-rules.md), section 5). Only a cleanup settlement takes `workflow_state`, the lock of the state script, for at most 2 seconds.
- **Single-Owner Worker Sidecars (`receipts/`)**:
  - `receipts/result-<groupId>-<taskDigest>-<request>.json`: written atomically under rank-4 request-slot lock `slot-*` by `t3-flow.py result` (stdout stays strict `event.schema.json`; `stderr` emits `T3_FLOW_DELIVERY_JSON=` with `[t3-report:...]` attestation; supports frozen archived `history[]` replay under `I-33`).
  - `receipts/cont-<groupId>-<taskDigest>-<opKeyHash16>.json`: independent human-direct continuation candidates published via `t3-flow.py result --human-direct --op-key <k>` (or replayed via `--receipt-id <rid>`), reconciled by active Dispatcher via `t3-flow.py group reconcile` (`I-23`, `I-28`, `I-29`).
  - `receipts/pub-<groupId>-<taskDigest>-<key16>.json`: independent PR-published milestone receipts via `t3-flow.py result --pr-published`, settled into `t3-flow-v1.settledPublications[]` only after dual-gate local + authoritative remote verification (`I-30`).
  - `receipts/standard-<groupId>-<taskDigest>.json` (+ `.lock`): sole mutable evidence path for grouped Standard checkpoints.
  - `receipts/cleanup-<groupId>-<commandId>.json` & `receipts/wake-ack-<groupId>-<receiptId>.json`: written by `group cleanup-receipt` and atomic `--deliver` / `group ack-wake`. A refused cleanup receipt is moved to `receipts/refused-cleanup-<groupId>-<commandId>-<attempt>.json`.
- **Atomic Delivery, Kill-Switch & Multi-Harness Stop Hook (`I-22`, `I-24`, `I-25`)**:
  - Producers support `--deliver` / `--no-send` and `group pending-deliveries --flush [--role lead|dispatcher]` (ACP primary transport; bare `t3` CLI lacking idempotency flags fails safe to `hostCall` + `ackCommand`; kill-switch precedence `--no-send` > `T3_FLOW_AUTO_DELIVER=0` > `~/.config/t3-workflow/reporting.json` / group `autoDeliver: false`).
  - Optional three-harness reporting `Stop` hook (`scripts/t3-reporting-guard.py`, installed independently via `install-skills.sh --hooks-only --reporting-hooks`) uses group-scoped 256-bit HMAC bind keys in `hook-state/bind-key-<groupId>.key` (zero token leakage into `board`/status/business JSON), 6 role-local self-dischargeable debts (`policy/stop_debt.py`), and a single-transaction `turnKey` budget breaker.
- **Read-Only Drift, Optional Kenotex Signal & Watchdog (`I-31`)**: `group board --json` and `group watchdog --json` (unpaginated, skipping autonomous-mode groups; optional `references/watchdog-template.md`) run per-item fail-soft sidecar/worktree drift checks and optional Kenotex hints (`group bind-kenotex`, ≤1 `/health` probe & ≤2.0s cumulative command HTTP budget).
- **Control Plane Subcommands**: `t3-flow.py group <bootstrap|bind-dispatcher|board|submit|claim|permit|verify-merge|complete|notify|pending-deliveries|freeze-cleanup|bind-cleanup|cleanup-receipt|settle-cleanup|remote-state|task-state|verify-task|wake|reconcile|ack-wake|bind-kenotex|lead-turn|lead-rotate|watchdog|validate|canonicalize>`.

## Rotation of the lead

A confirmed rotation moves the ownership of a Project Group from its lead to a fresh thread. Tasks, Dispatcher, epoch, scope
and settings stay as they are. The scripts make no host call: they return each one as a `hostCall`.

### Turn count

`group lead-turn --group G --lead T --file F|- [--reset]` records the run of the lead that is executing now. `F` is the answer
of `t3 thread show T --messages 0 --json` or of `t3_thread_read`. T3 numbers the runs of a thread, so the count is a difference
and several reports in one run change nothing. Skipped turns are included by the next report.

- The answer has `recorded`, `reason`, `leadTurnsSinceRotate`, `leadRefreshThreshold`, `leadRefreshDue` and `remind`. The exit
  code is 0 also when nothing was recorded.
- `remind` is true once for each reached multiple of the threshold. The default is 20. `group bootstrap
  --lead-refresh-threshold N` stores another positive number.
- A rotation and a takeover start the count again. `--reset` does so by hand. `prepare`, `cancel` and a repeated bootstrap do not.
- The count is in `t3-project-groups-v1/lead-turns/<groupId>.json`. A missing or damaged file reads as 0. `--reset` repairs it.
- `group board` shows the three `lead…` fields, and `leadRotation` for a group with a handoff.

### Commands

All of them are `t3-flow.py group lead-rotate <command> --group G --lead T`. `T` is the thread that calls. A refusal has a
nonzero exit code, says `lead-rotate refused: CODE: …` on stderr and writes nothing.

| Command | Behavior |
| --- | --- |
| `prepare --confirmed-by REF --summary-file FILE --file OBS` | The live lead writes a handoff that is valid for 30 minutes and gets the `t3_thread_launch` call. The same confirmation returns the same handoff and call |
| `accept --handoff ID --file OBS [--no-send]` | The new thread becomes the lead in one write, and the notifications for the lead are sent to it. A repeat by the new lead changes nothing and sends nothing |
| `cancel` | The live lead ends a pending handoff. It can be repeated |
| `status [--file OBS]` | Read-only. The `reads` it needs, or the open steps in `remaining` |
| `record --reviewed-through POSITION`, `record --continuation`, `record --archive-before OBS` | The three facts that the host cannot show again |
| `finish --file OBS`, `finish --waive REASON [--file OBS]` | Ends the follow-up when nothing is open, or after a yes of the user. It returns the deletion of the follow-up tasks |

`REF` is the message ID of the user's yes, or the claim ID of a Kerrigan answer that `accept --reply` admitted. Each reference
works for one handoff only, so a new handoff after a cancel or an expiry needs a new yes. The summary is plain text of at most
2,048 bytes. No line may start with a protocol marker.

`OBS` for `prepare` and `accept` is `{"answers": [{"tool": "…", "args": {…}, "result": {…}}]}` with verbatim host answers:

- `prepare`: `t3_thread_read` of the own thread, with earlier pages by `beforePosition` until the first message of the present
  run is included, and `list_thread_pull_requests` of the own thread with every page.
- `accept`: `t3_thread_list`, and `t3_thread_read` with exactly `{"threadId": T, "afterPosition": -1, "maxCharsPerItem": 20000}`.

`accept` checks that the former lead launched this very thread for this handoff: top level, same project, environment and
workspace, and an unchanged first message. It refuses a thread with another role, an expired or cancelled handoff, a group
whose lead has changed meanwhile, and a lead whose retirement is running.

### Follow-up

`status --file` takes the same form as `patrol-check`: the object `request` of the last answer and the `answers` to its
`reads`. Add the further pages. Observations expire after ten minutes. The action is `observe` (make the reads), `remaining`, `done` (run `finish`)
or `none`. Each entry of `remaining` has a `code` and a `hostCalls` list, a `command` or a question in `ask`. `status` judges
each step by what the host shows now, so repeat it after every interruption.

| Step | What to do |
| --- | --- |
| `pin` | Run the command with a fresh `--listing` and make its calls. Only the archive waits for this step |
| `wait` | A turn of the former lead runs or is queued, or it waits for something other than its watched PRs. Wait for it with the returned `t3_thread_wait`, at most four times. If the answer has `next`, end the turn: the host wakes this thread. If the thread stays busy, tell the user |
| `messages` | Handle each message that arrived in the old thread, oldest first, then run the `command`. See below |
| `patrol` | Run the returned `patrol-check` until it settles |
| `watches` | `continuation_missing`: run the command, then make its `schedule_task`. `watch_missing`: make the link and watch calls as the last calls of the turn. `watch_moved`: end the old watches. Every other code changes no watch: name the PRs and the reason to the user |
| `archive` | `still_pinned`: unpin. `ready`: save a new `OBS`, append its path to the command, run it, and make its archive call. Then run `status` with that answer in the file. `busy` and `attempt_outstanding`: try again in a later turn |
| `earlier_archive`, `lead_archived` | An earlier archive call cancelled a message, or hit the thread that leads again. Make the returned `unarchive`, or ask the user as the entry says |

**Messages of the old thread.** `runStatus` says whether the old lead already ran a message. Then read that answer and the group
commands first and do only what is still open. Take group notifications, commands and Worker results from the group state, a
peer reply with `collect`, and forward a wake of the coding slots. Repeat an instruction of the user to them before you act. A
Kerrigan answer that the old lead had not claimed belongs to an open item: quote it, and on a yes claim it with
`accept --local`. For an open item without an answer there, ask the question again and say that an earlier answer may not have
arrived. A group command for a message uses the `commandId` of its row, so a repeat never submits it twice. If a message
started no command, look for its effect first.

**Limits.** A quiet PR wakes nobody, so watches move only when a one-time task is proven to wake the new lead. The number of
such tasks is limited. T3 has no conditional archive: a message in the seconds before the archive call is cancelled. `status`
finds it. An archive that the user made is never undone without a question.

### Stored fields and recovery

`leadRotation` is the present handoff. A later one replaces it. `leadContinuity` survives that: `identityRequired`,
`usedConfirmations`, `acceptance` and `archiveAttempt`. From the first `accept` on, `group submit` and the writes of the grouped
session refuse a missing `--lead`. `group pending-deliveries` stays open to every caller.

| Situation | Next step |
| --- | --- |
| The answer of the launch was lost | Repeat the same `prepare` and its call, or find the thread with `t3_thread_list(clientRequestId)` |
| The new thread does not start, or the handoff expired | The old lead still leads. `cancel`, or ask again and `prepare` |
| `accept` stopped after its write | Repeat it, then send what `status` names in `pendingDeliveries` with `group pending-deliveries --flush --role lead` |
| `accept` or another command says `not_lead` or `handoff_accepted` | Another thread leads. The message has its link. Change nothing |
| The old window shall lead again | Wait until the turn of the present lead has ended, because it may hold an archive call. Then use `group bootstrap --takeover` after a yes |
| The group was closed or taken over | The handoff is dead and blocks nothing. `status` names what is left for the live lead |

## Slots of direct commands

`group prepare-direct` runs before each send of a `local-direct-legacy` task and `group complete --status dispatched` before each send of a
declared `crossRepo` task. Both take the slot, record `sendIntentAt` and `sendIntentBy` on the command, and share the window of 5 minutes,
the marker and the rejection rules of [cross-repo.md](cross-repo.md) section 8. The slot is free after `wip observe` or `group complete
--worker-read` proved the end of every marked run. `task-state` and `remote-state` store display bindings and free nothing. `group close`,
`settle-cleanup`, `reconcile` and `bootstrap` also update the registry. A run of a closed group that may still be live stays counted as an orphan.

## A settlement can ask for a correction

The first `group settle-cleanup` for a completed run compares the receipt, the registered build outputs and the disk. If they
do not agree, it answers `correct_receipt` instead of `organize_once`, and the task stays open. The Dispatcher sends the
returned message to the same Worker and binds the new run. After three corrections it answers `correction_exhausted`, and the
user decides. `retry_settle` means that a lock was busy or a record changed, and nothing was written. Fields, finding codes and
limits: [build outputs](build-outputs.md), sections 4 and 5.

## Settlement closes the leftovers of a task

The payload of `task.settle` may carry `inputDigest`, the digest of the Worker's worktree and cleanup manifest that the user has confirmed. `$t3-coordinator-cleanup` and the [settle message of the embedded view](native-ui-bridge.md#92-project-groups) set it. The Worker compares it with `check-inputs` before its first deletion and deletes nothing after a change.

`group settle-cleanup --confirm-organized` sets the task to `settled`. In the same write it closes what still belongs to this
task, for every transport mode:

| Item | Stored form |
| --- | --- |
| Command with the status `held`, except the settling one | `status: "rejected"`, `rejectedReason: "superseded_by_settlement"`, `rejectedAt`, `supersededByCommandId`, `supersededFromStatus: "held"`. The error, hold, claim and permit fields stay |
| Open decision | `status: "superseded"`, `resolvedAt`, `resolutionReason: "task-settled"`, `resolvedByCommandId` |
| `pub-*` receipt that nobody consumed | An entry in `tasks.<task>.supersededReceipts[]` of the group: `receiptId`, `contentDigest`, `kind`, `reason: "task-settled"`, `supersededByCommandId`, `supersededAt`, and `continuationCheck` if a pending check was waiting for it |
| Undelivered outbox items of these commands and decisions | `state: "superseded"` |

An item belongs to its own `taskId`. A decision without one belongs to the task of its `commandId`. If both exist and differ,
it stays open. Nothing else changes: no command in another status, no `result-*`, `cont-*` or `cleanup-*` receipt, no receipt
file, frozen envelope or flow record. What an unfinished `pendingGroupConvergence` owns stays as it is.

The answer with `"action": "settled"` has two additional fields of the same form, each list sorted:

```json
{"closed": {"commands": [], "decisions": [], "receipts": []}, "deferred": {"commands": [], "decisions": [], "receipts": []}}
```

`deferred` names leftovers that stay open: those of an unfinished convergence, or all of them when the flow record of the
task is damaged. A task without a flow record has no convergence. While another process holds the lock of the flow record,
the command fails with `dispatch busy` and writes nothing. A repeated call answers `already_settled` and changes nothing.

`contentDigest` covers the whole receipt file except `recordedAt`. If the file changes, the receipt is open again. All readers
of a publication (board, drift, candidates, idle, stop guard, Worker delivery, `reconcile` and the retirement) use this entry.
`group reconcile` answers such a receipt with `{"action": "duplicate", "kind": "superseded_by_settlement", "receiptId": "...",
"outbox": null}` and writes nothing. A closed publication still proves that the Worker reported it.

**A held command of a settled task is never executed.** This holds for each `held` command of a task whose `cleanupIntent` is
settled, except the settling command itself, whenever it was submitted. It can only be rejected, and the work is submitted
again under a new command ID. The Dispatcher rejects it only when the Main Window asks for that or `freeze-cleanup` names it.
A confirmed retirement may have accepted the command, and any change to it voids that confirmation:

| Command | Behavior |
| --- | --- |
| `group claim` | Skips it. With `--command` it is refused |
| `group permit`, in both forms, and every gate that authorizes a command | Refused |
| `group verify-merge` | `{"allowed": false, "action": "hold", "reasons": ["command_of_settled_task"], ...}`, no change |
| `group complete` | Only `--status rejected`, without a new claim. Every other status is refused |
| `group freeze-cleanup` of another cleanup | Refused while such a command is open. The error names the command IDs |

Each refusal contains `command_of_settled_task`. The one exception is a `reconcile.confirm` that an unfinished
`pendingGroupConvergence` owns: `group reconcile --resume-convergence` completes it, and nothing else can change it.
