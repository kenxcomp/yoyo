---
name: t3-coordinator-cleanup
description: Retire one T3 Code Coordinator and everything it owns after an explicit confirmation. Checks every Worker, Dispatcher, Project Group, session and patrol of this Coordinator first, shows blockers or a complete Dry-Run, then cleans and archives the Workers, disables sessions, closes groups and archives the Dispatchers and finally itself. Use only when the user asks to wrap up, clean up or retire this whole Coordinator (收尾并退役当前统筹线程). For one task use t3-task-cleanup.
---

# T3 Coordinator Cleanup

Run this in the Coordinator that shall retire, only on the user's explicit request. Autonomous mode, standing rules,
schedules and other agents can never confirm it.

Resolve `PLUGIN_ROOT` two levels above the **real** directory of this SKILL.md. Read
[the contract](../../references/coordinator-cleanup.md) before the first command. Answer the user in their language.

```bash
RETIRE="$PLUGIN_ROOT/scripts/t3-coordinator-cleanup.py"   # run both in the Coordinator's repository
T3CT="$PLUGIN_ROOT/scripts/t3-cleanup-targets.py"
```

## Rules

- The CLI decides. Execute only the action that `next` returned, once and unchanged. Never replace it with your own Git,
  T3 or workflow command, and never edit a record, the ledger or an evidence file.
- A `blocked`, `refused` or `halt` answer stops the run. Do not work around it.
- Never delete the Coordinator's checkout. A Worker's own worktree and its task branches stay unless the user selected them and
  every check succeeds. Then only the action `reclaim-targets` deletes them, never you.
- Threads that `scope` lists as unproven get no call at all, not even a read.
- Evidence files contain thread contents. Keep them in a private folder from `mktemp -d` and remove that folder at the end
  of each turn.

## Cleanup targets

Before the first `scope`, resolve once which targets of the Workers may be deleted. Read
[cleanup targets](../../references/cleanup-targets.md), sections 1 and 2, then run
`python3 -B "$T3CT" prompt --workflow coordinatorCleanup --thread "$T3CODE_THREAD_ID" --retirement`:

- `saved`: use its `choice` without a question, and tell the user what it selects.
- `prompt`: ask the user, and get `choice` from `choose`. Save the preference when `save` is not null.

Write `choice` to `$TARGETS`, a private file outside of the evidence folder that you keep until the run is confirmed. Pass `--targets "$TARGETS"`
to every `scope`, `collect`, `preflight` and `confirm`, also when nothing is selected. `next`, `status` and `check-inputs` do not take it. If `reasons` names a refused
choice, start again with `prompt`. A saved preference never replaces the Dry-Run or its code.

If an active run was confirmed without `--targets`, continue it without them.

## Evidence

Do this again before every `preflight`, `confirm` and `next`, starting a fresh folder per phase (or when expired):

1. `python3 -B "$RETIRE" scope --thread "$T3CODE_THREAD_ID" [--targets "$TARGETS"]`. On `refused`, tell the user the reason and stop.
2. `python3 -B "$RETIRE" collect --thread "$T3CODE_THREAD_ID" --dir "$D" [--targets "$TARGETS"]`. It runs the local reads itself.
3. For each request in `missing`, make exactly the call in `tool` and `args`, save the raw result as
   `$D/raw/<id>.json`, then run `collect` again. Read every page of a listing or message view and save them as one array,
   in the order in which you read them. For `pull_request_list`, also read each listed PR whose head and base branch are
   those of the request's `subject` with `pull_request_read`, and append these results to the array. An `active_children`
   request is always one single call. Save its answer as it is, also when it shows a further page.

`collect` can ask for another listing after it has read the threads, because the projects in which they really live decide.
Repeat step 3 until `missing` has nothing more that you can read.

If `t3_thread_read` answers `thread_not_found`, save that error object as the raw result: the thread was deleted. If any
other result cannot be read, go on without it. The CLI then names the missing evidence.

A request without `tool` is one that `collect` runs itself. For both `preflight` and `confirm` with `--targets`, if `preflight` returns `evidenceNeeded` or `confirm` refuses with `evidence_missing` because a target read remains unreadable, repeat `collect` on the **same** phase folder `$D` until no missing target request remains (three calls per unreadable request exhaust it so `preflight` emits retained `evidence_unreadable` rows and `confirm` reproduces the matching retained plan once the human confirmation message is present; start a new folder only if `$D` expired after 15 minutes), then re-run `preflight` or `confirm`.
Before `next`, collect without `--targets`.

## 1. Check

Run `preflight`. For `blocked`, list **all** blockers in one message, grouped by thread: what is wrong, the evidence and
the next step. If a blocker has `decisions`, explain what each one means in practice, and let the user decide per item.
Then run `preflight` again with one `--accept CODE:SUBJECT` per decision that the user made. Never accept anything that
the user did not name, and never suggest accepting everything.

If a settled Worker has `worker_reached` and the open commands, decisions or receipts of its task offer a decision, let the
user decide about each of these items instead of `retain`. Once all of them are accepted, `worker_reached` disappears and the
Worker is archived. `abandon-at-close` means that the question or held command is never carried out, and `acknowledge` that
nobody checks the publication any more. Name the content of each item, not only its ID.

For open work, recommend finishing it in the normal way first. If a session or patrol is running, recommend disabling it
before the confirmation, because its commands would void the plan.

## 2. Confirm

For `clean`, show the complete Dry-Run:

1. every thread with its verbatim `link`, role, branch, PR, worktree, status and merge proof;
2. the exact actions in order;
3. for each Worker, the three rows of its worktree, local branch and remote branch: deleted, conditional or kept, with the reason and every listed
   ignored file. Then everything else that stays, with the reason;
4. what was not checked, including other repositories, and the state of simulators. Explain `idle_children`: a child of this
   Coordinator that is idle, but has background work or waits for input, may have been missed. If a Worker has the note
   `lost_message_not_checked`, say that a message to it that was cancelled earlier cannot be found any more.

Include every text of `mustInclude` unchanged, all in the same turn, and each action as the plain line given
there. `confirm` checks this.

Say plainly that child worktrees, temporary branches and the worktrees listed for deletion cannot be restored afterwards, and that archived
threads can. A `conditional` worktree is removed only if the cleanup of its task clears the named files.
Then ask the user to send the `code` as a message of its own while this thread is idle, and end the turn. An answer in a
dialog does not count.

In the next turn start a fresh confirmation folder `$D`, collect the human message and target evidence (repeating `collect` on that **same** `$D` up to three times for any unreadable target request if `confirm` returns `evidence_missing`), and run `confirm` with the same `--accept` and `--targets` options and the digest of the plan that you showed. On
`plan_changed`, show what `preflight` says now and ask again. On `confirmation_queued`, ask the user to send the code
again. On `plan_not_shown`, show the complete Dry-Run again and ask for the code again. On `confirmation_not_human`,
explain that only the user's own message in the app counts.

## 3. Execute

Repeat with fresh evidence: call `next`, execute, then call `next` with the result.

| Answer | Do |
| --- | --- |
| `action`, `kind: host` | Make this T3 call. Use `--result ok` or `--result refused` in the following `next` |
| `action`, `kind: command` | Write `files`, replace their placeholders and run `argv`. A command that fails counts as refused. For `settle-task`, forward each `delivery.fallback[].hostCall` and run its `ackCommand` |
| `action`, step `reclaim-targets` | See below |
| `action`, `kind: message` | See below |
| `wait` | Tell the user what is running and end the turn. A milestone usually continues the run. Say that they can also write here at any time |
| `wait` with `wake_unsent` | Forward the `delivery.fallback` of the last command now, run its `ackCommand` and call `next` again. If that fails, tell the user. The next run returns the command again |
| `wait` with `dispatcher_stalled` | Tell the user what `message` says. If they agree, send the Dispatcher a message to finish it. Then end the turn |
| `halt` | Report `reason`, `message` and `changes`, and what is already done. With `final: true` a new check and confirmation are needed. Otherwise collect the evidence again |
| `done` | Stop |

If an answer was lost, for example after an interrupted turn, call `next` without `--result`. Never repeat a call
yourself.

If the action is `unarchive-worker` or `unarchive-dispatcher`, tell the user that the last message to that thread was
cancelled and must be sent again.

**`reclaim-targets`.** Fill a new folder `$E` with
`python3 -B "$T3CT" observe --retirement "$T3CODE_THREAD_ID" --action "$ACTION_ID" --evidence "$E"`, where `$ACTION_ID` is the `id` of the action, and add the results of its
`missing` requests as in the section Evidence. Then replace `{evidence}` in `argv` with `$E` and run it. On `evidence_needed` repeat both with another new folder and the same
action. On `finished` tell the user the three rows and call `next --result ok`, also when a target was kept. On `refused` use `--result refused`. On `busy` or without an answer
call `next` without `--result`.

**`deliver-summary`.** Write the final summary from `summary` as your final reply of the turn. Include every text of
`mustInclude` unchanged. Say that archiving this thread is the next step, not that it happened. Ask the user to send
`code` to go on, and end the turn.

**`archive-self`.** This is the last call. After it, call nothing else and write nothing else.

## Resume

After an interruption run `status`. For `active`, continue with section 3. For `halted`, start again with section 1:
finished work is recognized. For `damaged`, stop and show the user the file. Never delete an active ledger.
