# Live run of the watch move (LR-08, checks D13 and D14)

Run on 2026-12-29 (UTC) on the real T3 host with two disposable threads, one disposable Project Group in a scratch clone, and the empty draft pull request https://github.com/kenxcomp/yoyo/pull/62. No real coordinator, group or pull request took part. Thread A was the first lead, thread B the one that `prepare` launched. Both were agents that followed the new skill section and ran the scripts of this branch.

| Time | Thread | Step | Result |
| --- | --- | --- | --- |
| 17:23:33 | A | `group bootstrap`, `group lead-turn` with the `t3` CLI | Recorded, 1 of 20 |
| 17:23:41 | A | `watch_pull_request` without a link before it | `watching: true`. On this host the watch also creates the link |
| 17:24:22 | A | `lead-rotate prepare`, then `t3_thread_launch` as returned | Thread B started, turn of A ended |
| 17:25:25 | B | `lead-rotate accept` | Accepted with the unchanged launch message |
| 17:26:03 | B | `pin` step | Thread out of the background group and pinned |
| 17:26:56 | B | `wait` step | **Stopped: `lead_active` for ever**, see below |
| 17:28:44 | B | `status` after the fix | `continuation_missing` |
| 17:29:03 | B | `record --continuation`, `schedule_task` as returned | One task, `nextRunAt` in the future, `enabled: true`, no field `blockedByPolicy`, bound to B |
| 17:29:09 | B | `watch_missing`: `link_pull_request`, `watch_pull_request`, end of the turn | Both threads watch |
| 17:30:52 | B | The one-time task started the next turn. The quiet pull request woke nobody | `watch_moved` |
| 17:31:17 | B | `unwatch_pull_request` on A | Only B watches. A changed from `waiting` to `completed` |
| 17:31:42 | B | `record --archive-before`, archive of A | `status` with the answer says `done` |
| 17:32:00 | B | `finish`, `delete_scheduled_task` as returned | Finished, no task left, no further continuation used |

## Defect found and fixed

The host shows a finished thread that watches a pull request as `status: "waiting"` with `activeRunId: null` and one entry `{"taskId": "pull-request-watch:<host>/<repository>#<number>", "kind": "monitor", "awaited": true}` for each watch in `pendingBackgroundTasks`. The step `wait` took this for a running turn. The step that ends the watch comes later, so no lead with a watched pull request could ever finish the follow-up. The fake host did not show this state.

`lead_evidence.is_busy` now treats a thread that waits only for such tasks as idle. Any other task, an active run or a pending request keeps it busy, and the archive still needs a thread without background tasks. The fake host shows the real state, and `test_lead_rotate_unit.Busy` fixes the table. The second half of the run used the fix.

## Host facts

- A one-time task that has run stays listed with `enabled: true` and `nextRunAt: null`. The script ignores it, as designed.
- The watch call returned before the turn ended. A turn of a scheduled task can delete this task and goes on.
- The draft state is not in `state`, which says `open`.

## Not covered here

Open messages, a patrol session, a pinned former lead and a lost answer of the watch call did not occur. The fake host covers them. The user's yes was replaced by a message of the task thread.

## Cleanup

Pull request closed, its branch deleted, both threads archived, no scheduled task left, scratch clone deleted.
