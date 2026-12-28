# Machine-wide cap for coding Workers

One private registry per operating-system account limits how many coding and build-verification Workers run at the same time, over all repositories, groups and streams. The default is 3. This file defines the commands, answers and record shapes. [Policy](policy.md) describes the preference layers and [communication](communication.md) the protocol around it.

## 1. What counts

| Launch or send | Counted |
| --- | --- |
| `prepare`, workflow tier `tdd`, Stage 1: launch, resolution, plan approval | no |
| `prepare`, workflow tier `tdd`, Stages 2 and 3 | yes |
| `prepare`, workflow tier `small-direct`, every run | yes |
| `prepare`, workflow tier `single-track`, Stage 1 without implementation authorization | no |
| `prepare`, workflow tier `single-track`, plan approval and every run with implementation authorization, so every run of the `standard` strategy | yes |
| `local-direct-legacy`: `task.launch`, `task.resolve`, `task.steer` | yes |
| Declared `crossRepo` target on this machine: `task.launch`, `task.resolve`, `task.steer` | yes, for the target repository |
| Declared `crossRepo` target on a linked machine | no |
| Cleanup and retirement | no |

Limits of the guarantee. These are neither refused nor counted: an undeclared `remote-legacy` launch, a raw `non-shared-legacy` card, a raw host call, an older plugin version, and a run that a person starts directly. Use the declared `crossRepo` form for work in another repository of this machine.

## 2. Preferences

```bash
python3 -B scripts/t3-policy.py wip --scope global|project [--repo PATH]
python3 -B scripts/t3-policy.py wip --scope global|project [--repo PATH] (--set N | --clear) --revision REVISION
```

The answer is `{"revision", "scope", "configured": {"global": N|null, "project": N|null}, "effective": {"global": N, "project": N|null}}`. `N` is an integer from 0 to 1024. An unset global value is effectively 3, and an unset project value adds no ceiling. `0` removes that ceiling. If both are positive, both apply. A write with an old revision fails and changes nothing. A write runs an allocation pass afterwards, and its answer can have the key `wip` (section 4).

The value is stored as `wipCap` in `global_layer` and in `project.<key>` of `strategy.json`. The answers of `t3-policy.py preferences` and of the settings panel do not contain it. An invalid stored value refuses every admission with `invalid wip cap`. An invalid `metrics` field does not.

## 3. Admission

`prepare`, `group prepare-direct` and `group complete --status dispatched` admit a run or queue it. An admitted request gives the answer that it always gave. A request that has to wait gives this answer with exit 0:

```json
{"outcome": "queued_for_wip_slot", "ticketId": "…", "position": 1, "stage": 2, "reason": "global_full",
 "ceilings": {"global": 3, "project": null}, "recovery": {"state": "arming", "armId": "…", "hostCall": {}, "armCommand": "…"}}
```

`position` counts all waiting tickets of the machine from 1. `stage` is null for the marked modes. `reason` is `global_full`, `project_full` or `older_ticket`. The answer has no `message`, `hostCall`, `modelSelection` or `clientRequestId` at the top level. The flow record, the command, its claim, its permit and the decision do not change. Do nothing for this task until the wake arrives, then repeat the same command. A changed epoch, batch or HOST selection does not lose the place.

`group claim` returns the group's own waiting tickets as `wipTickets` if there are any, in the shape of section 6.

### Direct launches and sends

```bash
python3 -B scripts/t3-flow.py group prepare-direct --group G --command C --dispatcher D --epoch N [--worker-read PAGES]
```

This is for `task.launch`, `task.resolve` and `task.steer` of a `local-direct-legacy` task. Run it before the host call. The admitted answer is `{"outcome": "ready", "commandId", "marker"}`. `marker` is `[t3-xrepo:<group>:<command>]` and must be a line of its own in the message, for a launch the first one. The command records `sendIntentAt` and `sendIntentBy`. A repeated call by the same Dispatcher within 5 minutes gives the same answer. After that, or from another Dispatcher, it gives `{"outcome": "reconcile_required", "sendIntentBy"}`. `group task-state` stores display bindings and never changes a lease.

A declared cross-repository command uses `group complete --status dispatched` in the same way, then `worker-launch` or `worker-send`.

### A choice or steer for a task that still has a lease

A `task.steer` joins the lease with `--worker-read`, the saved message pages that show the marked run of the lease as `running`. A `task.resolve`, and a steer without such pages, gives this answer with exit 0 and changes nothing:

```json
{"outcome": "wip_observation_required", "admissionId": "…", "threadId": "…", "environmentId": "local", "observeCommand": "…"}
```

Read that thread, run `wip observe`, and repeat the command.

### Completion

`group complete --status completed` of a `task.resolve` or `plan.approve` fails with `wip_dispatch_missing` while its counted run has not been dispatched. Reject or hold is always possible. A TDD plan approval is exempt.

## 4. Release and wake

A consumed or reconciled terminal event of a run (`stage.completed`, `decision.required`, `blocked`, `failed`, `task.completed`) releases its lease. In the marked modes `wip observe` or `group complete --worker-read` releases it, also when the command was completed before. Run one of them whenever such a run ends, also with a decision: a report or notification releases nothing. Free capacity goes to the oldest eligible ticket as an offer for 10 minutes. An offer that nobody uses is withdrawn at the next allocation pass. Its ticket keeps its place and gets no new offer for 10 minutes, then 20, up to 4 hours. A repeated request of its owner ends this delay.

Each command that changes the registry can add the key `wip` to its answer. It is absent when there is nothing to do.

```json
{"wip": {"wakes": [{"wakeId": "…", "kind": "offer", "targetThreadId": "…", "status": "fallback_host_call",
                    "hostCall": {"tool": "t3_thread_send", "args": {}}, "ackCommand": "…"}],
         "recovery": {}, "debt": "wip_registry_damaged"}}
```

`status` is `delivered` or `fallback_host_call`. In the second case execute `hostCall` and then `ackCommand`, which is `t3-flow.py wip ack-wake --wake ID --target THREAD` and answers `{"acked": true}`. `clientRequestId` is stable for one wake and target. The kill switches of automatic delivery apply. `debt` says that the result was saved but the registry was not updated. It never fails the command.

The message is one of these tags, a line break and one JSON object. It has scheduling identity only.

| Tag | Target | Fields |
| --- | --- | --- |
| `T3_WIP_WAKE_V1` | Dispatcher of the group, or the coordinator of an ungrouped task | `offerId`, `ticketId`, `groupId`, `coordinator`, `taskId`, `stage`, `commandId` |
| `T3_WIP_ATTENTION_V1` | `leadThreadId` of the group, or the coordinator of an ungrouped task | `reason`, `groupId`, `coordinator`, `taskId`, `dispatcherThreadId`, `ticketId`, `admissionId` |

An attention `reason` is `wake_undelivered`, `offer_unanswered` or `receipt_unconsumed`. Fields without a value are null. The Main Window reads the Dispatcher thread. If it is alive, it forwards the wake. If it is confirmed dead, it rotates the Dispatcher.

## 5. Observation and recovery

```bash
python3 -B scripts/t3-flow.py wip observe --admission ID --file OBSERVATION
python3 -B scripts/t3-flow.py wip recover [--arm ID] [--json]
python3 -B scripts/t3-flow.py wip arm (--arm ID | --unavailable)
python3 -B scripts/t3-flow.py wip drop --ticket ID
python3 -B scripts/t3-flow.py wip repair [--accept-lost-registry]
python3 -B scripts/t3-flow.py wip inspect [--json]
```

They need no repository as the working directory and always print one JSON object.

**`observe`** takes one closed object with `environmentId`, `threadId` and one of:

- `"run": {"runId", "status", "idle"}`, the bound run
- `"pages"` and `"idle"`, the message pages in the format of `--worker-read`. An active run or a pending request in the header of the newest page overrules `idle: true`
- `"error": {"_tag", "code", "message"}`, the host's error object

The answer is `{"outcome": "released" | "held" | "already_released", "admissionId", "reason"}` and can have `wip`. `held` changes no count and marks the lease suspect. Only `thread_not_found` for the exact recorded thread proves an end, any other error code does not. A malformed file fails.

**`recover`** answers `{"outcome", "actions", "recovery"}`. `outcome` is `active`, `retired` (nothing waits any more) or `foreign_arm` (this ID is not the current one). Execute only the actions:

| `kind` | Fields |
| --- | --- |
| `deliver_wake` | the fields of a wake in section 4, without its own `kind` |
| `read_thread` | `admissionId`, `threadId`, `environmentId`, `runId`, `observeCommand` with `<OBSERVATION>` in place of the file |
| `delete_schedules` | `titleContains`, the arm ID |

**`recovery`** in every answer has `state` (`idle`, `arming`, `armed`, `stale`, `unavailable`) and `armId`. While the ID is unconfirmed, an answer that queues a ticket or creates or delivers a wake also has `hostCall`, a `schedule_task` call, and `armCommand`. Execute both. The call has the title `Yoyo WIP recovery <arm ID>`, the request ID `wip-recovery-<arm ID>`, an interval of 900000 ms, `bindToCurrentThread: false` and `freshSession: true`, so all its runs share one thread and one worktree. `wip recover --arm ID` also confirms the ID. An armed ID without a tick for 45 minutes is `stale`, and the next answer of this kind starts a new ID. If the host has no schedule tools, run `wip arm --unavailable`. It changes only the state `arming` to `unavailable` and answers the state. The mark is a warning: `recovery` has `"warning": "wake_recovery_unavailable"`, and until an ID is confirmed only releases wake the queue. The ID stays unconfirmed, so later answers still have `hostCall` and `armCommand`. A host with the tools executes them, which ends the mark. A host that already reported that it has none ignores them.

**`drop`** withdraws the ticket of a request that nobody will repeat, for example a queued ungrouped task that the user cancelled. It answers `{"outcome": "dropped" | "not_waiting", "ticketId"}` and can have `wip`. Nothing was sent for a ticket, so this ends no run. An admitted request is `not_waiting`. The ticket of a grouped task ends by itself when its command is rejected or its task or group is closed.

**`repair`** answers `{"outcome": "restored" | "reset" | "not_needed", "generation"}`. Damage refuses every admission, also with a ceiling of 0, and every payload: `wip_registry_damaged`. The mirror restores everything. Without a valid mirror, `repair` fails with `wip_registry_lost` until it gets `--accept-lost-registry`. It then starts an empty registry. A run from before the loss is not counted until its next managed step, and old tickets are not woken, so repeat their requests. Never delete the folder `~/.config/t3-workflow/wip/`: that looks like first use.

Further refusals: `wip_registry_busy` (repeat the command), `wip_request_closed` (the record no longer shows the request as open, so there is no payload; read the current state and do not send), `wip_registry_unsupported` (a newer version wrote it), `wip_registry_unsafe` (a link, a foreign owner or an open mode).

## 6. Inspection

`wip inspect` prints this object. `group board` has the same object as `wip`, next to `group` or `groups`, and a task with a ticket has `"scheduling": {"outcome": "queued_for_wip_slot", "ticketId", "position", "reason"}`. Both only read. They create no file.

| Key | Value |
| --- | --- |
| `state` | `fresh`, `ready`, `damaged` or `unsupported` |
| `generation` | number, null without a valid registry |
| `ceilings` | `{"global": {"limit", "used"}, "projects": [{"projectKey", "limit", "used"}]}`. `used` counts leases and offers |
| `leases` | `admissionId`, `state` (`reserved` or `active`), `mode`, `operation`, `stage`, `taskId`, `groupId`, `coordinator`, `sourceProject`, `executionProject`, `threadId`, `runId`, `commands` (command IDs without proof), `suspect`, `orphan`, `excess` |
| `tickets` | in order: `ticketId`, `position`, `eligible`, `reason`, `taskId`, `groupId`, `coordinator`, `stage`, `operation`, `commandId`, `sourceProject`, `executionProject`, `offerId` |
| `recovery` | section 5, without calls |
| `override` | null or `{"at", "generation"}` of an accepted loss |
| `diagnostics` | codes, for example `mirror_stale` or `wip_registry_damaged` |

`sourceProject` and `executionProject` are `{"projectKey", "name"}`, where `name` is the last part of the path. The object has no absolute path, message text, card, resolution or selection. `mode` is `local-v2`, `v1`, `local-direct-legacy` or `cross-repo`. A ticket `reason` can also be `deferred`, `offered` or `owner_unreachable`. An orphan is a lease whose group is gone or closed. An excess lease was counted above the ceiling, because its run may be live.

## 7. Files and rollback

`~/.config/t3-workflow/wip/` has mode `0700` and holds `registry.json`, `registry.mirror.json` and `registry.lock` with mode `0600`. To turn the cap off, set the ceilings to `0`, `wip drop` the tickets that nobody will use, and run `wip recover` until it answers `retired`, then execute its last action. Keep the folder for a later installation.

A sent launch of the marked modes without a bound thread cannot be observed. Bind it or reject its command before you force the group closed. Otherwise it stays counted as an orphan, and only a higher ceiling makes up for it.
