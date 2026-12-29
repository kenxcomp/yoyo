# Rotation of the lead

A confirmed rotation moves the ownership of a Project Group from its lead to a fresh thread. Tasks, Dispatcher, epoch, scope
and settings stay as they are. The scripts make no host call: they return each one as a `hostCall`.

## Turn count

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

## Commands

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

## Follow-up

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

## Stored fields and recovery

`leadRotation` is the present handoff. A later one replaces it. `leadContinuity` survives that: `identityRequired`,
`usedConfirmations`, `acceptance` and `archiveAttempt`. From the first `accept` on, `group submit`, `group bind-dispatcher` and the
writes of the grouped session refuse a missing `--lead`. `group pending-deliveries` stays open to every caller.

| Situation | Next step |
| --- | --- |
| The answer of the launch was lost | Repeat the same `prepare` and its call, or find the thread with `t3_thread_list(clientRequestId)` |
| The new thread does not start, or the handoff expired | The old lead still leads. `cancel`, or ask again and `prepare` |
| `accept` stopped after its write | Repeat it, then send what `status` names in `pendingDeliveries` with `group pending-deliveries --flush`. Give no `--role`: a moved notification counts as one of the Dispatcher |
| `accept` or another command says `not_lead` or `handoff_accepted` | Another thread leads. The message has its link. Change nothing |
| The old window shall lead again | Wait until the turn of the present lead has ended, because it may hold an archive call. Then use `group bootstrap --takeover` after a yes |
| The group was closed or taken over | The handoff is dead and blocks nothing. `status` names what is left for the live lead |
