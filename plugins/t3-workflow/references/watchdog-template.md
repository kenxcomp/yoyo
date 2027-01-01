# Non-Autonomous Read-Only Watchdog Template (`schedule_task`)

Use this strictly **read-only** prompt when scheduling an optional periodic patrol in non-autonomous mode (`schedule_task`). It NEVER mutates Git, workflow files, group commands, or autonomous sessions.

## Prompt Template

```text
Run a read-only Project Group drift check in the current repository:

1. Execute:
   `python3 -B <plugin-dir>/scripts/t3-flow.py group watchdog --json --list-thread-reads`
   `threadReads` lists the host reads that can show whether a Worker still runs. Autonomous-mode groups are skipped automatically.
2. If `threadReads` is not empty, make each listed `t3_thread_read` call with exactly its `args`. Directly before each call note the UTC time. Save the unchanged answers to a new temporary file outside the repository:
   `{"answers": [{"tool": "t3_thread_read", "args": {...}, "observedAt": "2026-01-02T12:00:00Z", "result": <the unchanged answer>}]}`
   Each answer has its own `observedAt`. Never use the time at which you write the file. Save a failed read (for example `thread_not_found`) unchanged too. Never fill in a field that the host left out.
3. Within two minutes of the first read execute:
   `python3 -B <plugin-dir>/scripts/t3-flow.py group watchdog --json --thread-observations <file>`
   If there was nothing to read, use the answer of step 1.
4. If `totalDriftCount == 0` and there are no `observationErrors`, finish silently with a one-line status note ("No reporting drift detected").
5. Otherwise report ONLY the groups and tasks with drift. For each item name the group, the task, the code (for example `unconsumed_continuation_receipt`, `pending_group_convergence`, `unacked_outbox_lead`, `worker_wake_unacked`, `stop_breaker_tripped`, `orphan_running_task`, `test_gate_run_orphaned`, `test_gate_run_stalled`), its `runId` and `gateRunId` where present, and its `recovery` text or the single suggested manual reconciliation or flush command. Report `observationErrors`, `worker_observation_error` and `test_gate_probe_error` as missing evidence, never as a finding about the Worker or the run.
6. Strictly read-only: NEVER run `submit`, `notify`, `reconcile` write, `prepare`, `consume`, `abort-run`, `merge`, or Git write commands from this watchdog, never send a message to a Worker, and never end a process. A command in `recovery` is only for the report.
```

A patrol without host tools can run `group watchdog --json` alone. It still finds stale, stalled and unsettled test-gate runs, but it cannot tell whether a Worker has ended. The codes and the recovery are in [communication](communication.md#runtime-diagnosis-of-workers-and-test-gate-runs).
