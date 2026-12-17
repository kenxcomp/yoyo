# Non-Autonomous Read-Only Watchdog Template (`schedule_task`)

Use this strictly **read-only** prompt when scheduling an optional periodic patrol in non-autonomous mode (`schedule_task`). It NEVER mutates Git, workflow files, group commands, or autonomous sessions.

## Prompt Template

```text
Run a read-only Project Group drift check in the current repository:

1. Execute:
   `python3 -B <plugin-dir>/scripts/t3-flow.py group watchdog --json`
2. Inspect `groupsWithDrift` and `totalDriftCount` (autonomous-mode groups are skipped automatically).
3. If `totalDriftCount == 0`, finish silently with a one-line status note ("No reporting drift detected").
4. If `totalDriftCount > 0`, summarize ONLY the drifted groups/tasks, their drift codes (for example `unconsumed_continuation_receipt`, `pending_group_convergence`, `unacked_outbox_lead`, `worker_wake_unacked`, `stop_breaker_tripped`), and the single suggested manual reconciliation or flush command for the user.
5. Strictly read-only: NEVER run `submit`, `reconcile` write, `prepare`, `consume`, `merge`, or Git write commands from this watchdog.
```
